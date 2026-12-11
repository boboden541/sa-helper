"""Каскадное удаление проекта: внешние ключи вокруг задачи (СТ FNR_17 §4.7.1, AH-298).

Номер 0024 из СТ занят на main (0024_ensure_worktree_working_statuses), 0025 занята
AH-280 (состояние конвейера проекта) — берём следующий свободный, как в 0025.

Меняется только поведение внешних ключей, данные не переписываются (СТ §4.7.1.2 п.8;
НФТ §4.7.1.5: ≤10 с на объёме стенда, ≤60 с на 1M строк — замер в отчёте AH-298).
Имена ограничений — реальные имена в базе (pg_constraint, сверены 08.12.2026 и
10.12.2026), рисунком — 0012_psi_run_item_snapshot (drop/create с ondelete).

- задачи, чеклисты, ветки, документы и прогоны ПСИ — каскад от родителя
  (СТ §4.7.1.4, пять ключей ON DELETE CASCADE);
- ссылка пункта ПСИ на задачу-баг — очищается, а не блокирует удаление (SET NULL);
- ключ task.story_id (задача → история) НЕ меняется: защитная сетка В-1
  (решение владельца 10.12.2026 — отвязка чужих задач сценарием 4.7.3).

Понижение возвращает всем шести ключам прежнее поведение (блокировка родителя);
проходит и после удаления проектов — меняются только ограничения.

Revision ID: 0026
Revises: 0025
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (ограничение, таблица, родитель, колонка, родительская колонка)
# поведение upgrade — ON DELETE CASCADE, кроме ссылки пункта ПСИ на задачу-баг
_CASCADE_KEYS = [
    ("fk_task_project_id_project", "task", "project", "project_id"),
    ("fk_checklist_task_id_task", "checklist", "task", "task_id"),
    ("fk_task_branch_task_id_task", "task_branch", "task", "task_id"),
    ("fk_psi_document_story_id_task", "psi_document", "task", "story_id"),
    ("fk_psi_run_psi_doc_id_psi_document", "psi_run", "psi_document", "psi_doc_id"),
]
_SET_NULL_KEYS = [
    ("fk_checklist_item_bug_task_id_task", "checklist_item", "task", "bug_task_id"),
]


def upgrade() -> None:
    for name, table, referred, column in _CASCADE_KEYS:
        op.drop_constraint(name, table, type_="foreignkey")
        op.create_foreign_key(name, table, referred, [column], ["id"], ondelete="CASCADE")
    for name, table, referred, column in _SET_NULL_KEYS:
        op.drop_constraint(name, table, type_="foreignkey")
        op.create_foreign_key(name, table, referred, [column], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    # прежнее поведение всех шести ключей — без действия при удалении родителя
    for name, table, referred, column in [*_SET_NULL_KEYS, *_CASCADE_KEYS]:
        op.drop_constraint(name, table, type_="foreignkey")
        op.create_foreign_key(name, table, referred, [column], ["id"])
