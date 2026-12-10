"""Состояние конвейера проекта и стоп-отметки прогонов (СТ FNR_17 §4.1.1, задача AH-280).

Номер 0023 из эскиза СТ занят на main (0023_task_auto_latches) — берём следующий
свободный (план AH-278 §3). Поведение системы не меняется: только схема и умолчания
для существующих строк (server_default при ADD COLUMN — данные не переписываются):

- project: пауза конвейера (флаг+время+автор+причина) и состояние пути
  (ok|missing|readonly|unknown + время проверки + деталь);
- task_run: время запроса на остановку и время фактической остановки;
- task_artifact: 4-й вид отчёта handoff (лимит 20000 знаков).

Имена CHECK в migration — короткие (alembic по конвенции добавит префикс таблицы:
в БД будет ck_project_ck_project_pause_state — образец 0016/факт AH-280 §2).

ПРЕДУСЛОВИЕ ПОНИЖЕНИЯ (downgrade) — СТ §4.1.1.2.8, §3.2 этап 3: рукописные
артефакты вида handoff удаляются и паузы проектов снимаются ОПЕРАТОРОМ ДО
понижения — downgrade восстанавливает трёхзначный CHECK вида отчёта и снимает
столбцы, записи он НЕ удаляет и паузы НЕ снимает (на живых данных с handoff
восстановление упадёт; чистая БД теста миграций проходит безусловно).

Revision ID: 0025
Revises: 0024
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- project: пауза конвейера + состояние пути (СТ §4.1.1.4) ---
    op.add_column(
        "project",
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "project", sa.Column("paused_at", pg.TIMESTAMP(timezone=True), nullable=True)
    )
    op.add_column("project", sa.Column("paused_by", pg.UUID(), nullable=True))
    op.add_column("project", sa.Column("pause_reason", sa.Text(), nullable=True))
    op.add_column(
        "project",
        sa.Column(
            "path_status", sa.String(16), nullable=False, server_default=sa.text("'unknown'")
        ),
    )
    op.add_column(
        "project", sa.Column("path_checked_at", pg.TIMESTAMP(timezone=True), nullable=True)
    )
    op.add_column("project", sa.Column("path_detail", sa.Text(), nullable=True))
    # автор паузы: удаление учётной записи очищает автора, а не блокирует (СТ §4.1.1.2.5);
    # имя совпадает с выводом конвенции fk_%(table)s_%(column_0_name)s_%(referred_table)s
    op.create_foreign_key(
        "fk_project_paused_by_user", "project", "user", ["paused_by"], ["id"], ondelete="SET NULL"
    )
    op.create_check_constraint(
        "ck_project_pause_state",
        "project",
        "(paused = false AND paused_at IS NULL) OR (paused = true AND paused_at IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_project_path_status",
        "project",
        "path_status IN ('ok', 'missing', 'readonly', 'unknown')",
    )

    # --- task_run: отметки остановки (СТ §4.1.1.4) ---
    op.add_column(
        "task_run", sa.Column("stop_requested_at", pg.TIMESTAMP(timezone=True), nullable=True)
    )
    op.add_column("task_run", sa.Column("stopped_at", pg.TIMESTAMP(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_task_run_stop_state", "task_run", "stopped_at IS NULL OR stop_requested_at IS NOT NULL"
    )

    # --- task_artifact: 4-й вид handoff с лимитом 20000 знаков (СТ §4.1.1.4) ---
    op.drop_constraint("ck_task_artifact_kind", "task_artifact", type_="check")
    op.create_check_constraint(
        "ck_task_artifact_kind",
        "task_artifact",
        "kind IN ('dev_report','review_report','qa_report','handoff')",
    )
    op.create_check_constraint(
        "ck_task_artifact_handoff_len",
        "task_artifact",
        "kind <> 'handoff' OR char_length(body_md) <= 20000",
    )


def downgrade() -> None:
    # Порядок зеркальный upgrade. Предусловие оператора — в docstring модуля:
    # handoff-артефакты удалить и паузы снять ДО понижения; записи не трогаем.
    op.drop_constraint("ck_task_artifact_handoff_len", "task_artifact", type_="check")
    op.drop_constraint("ck_task_artifact_kind", "task_artifact", type_="check")
    op.create_check_constraint(
        "ck_task_artifact_kind",
        "task_artifact",
        "kind IN ('dev_report','review_report','qa_report')",
    )

    op.drop_constraint("ck_task_run_stop_state", "task_run", type_="check")
    op.drop_column("task_run", "stopped_at")
    op.drop_column("task_run", "stop_requested_at")

    op.drop_constraint("ck_project_path_status", "project", type_="check")
    op.drop_constraint("ck_project_pause_state", "project", type_="check")
    op.drop_column("project", "path_detail")
    op.drop_column("project", "path_checked_at")
    op.drop_column("project", "path_status")
    op.drop_column("project", "pause_reason")
    # FK fk_project_paused_by_user уходит вместе со столбцом (DROP COLUMN)
    op.drop_column("project", "paused_by")
    op.drop_column("project", "paused_at")
    op.drop_column("project", "paused")
