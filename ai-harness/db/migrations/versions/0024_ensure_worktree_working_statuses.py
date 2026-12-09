"""ensure_worktree на рабочих статусах git-типов задач (решение владельца
09.12.2026 «ветка создаётся до реализации»): демон сам заводит ветку
task/<код> + worktree при входе задачи в любой рабочий статус — агент
физически не может закоммитить мимо ветки, merge-before-done всегда
находит чистую ветку, «рабочая копия не чиста» исчезает как класс.

Revision ID: 0024
Revises: 0023
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# рабочие статусы (агенты работают во всех — не только in_progress:
# ревьюер/тестировщик обязаны видеть код задачи в её ветке до слияния)
WORKING = ("todo", "in_progress", "review_ready", "in_review", "qa_ready", "in_testing")
# только типы, чьи агенты пишут код; story не трогаем — досье истории
# (sa_documentation) пишется декомпозитором в главный checkout, worktree
# увело бы его в одноразовый каталог (gitignored — уборка удаляет безвозвратно)
TYPES = ("common_task", "bug")


def upgrade() -> None:
    for status in WORKING:
        op.execute(
            sa_text(
                f"""
                UPDATE flow_status fs
                SET behaviors = fs.behaviors || '["ensure_worktree"]'::jsonb
                FROM flow_version fv
                JOIN task_type tt ON tt.id = fv.task_type_id
                WHERE fs.flow_version_id = fv.id
                  AND fv.is_current
                  AND tt.key IN ('{"', '".join(TYPES)}')
                  AND fs.status_key = '{status}'
                  AND NOT fs.behaviors @> '["ensure_worktree"]'::jsonb
                """
            )
        )


def sa_text(text: str):
    import sqlalchemy as sa

    return sa.text(text)


def downgrade() -> None:
    for status in WORKING:
        op.execute(
            sa_text(
                f"""
                UPDATE flow_status fs
                SET behaviors = fs.behaviors - 'ensure_worktree'
                FROM flow_version fv
                JOIN task_type tt ON tt.id = fv.task_type_id
                WHERE fs.flow_version_id = fv.id
                  AND fv.is_current
                  AND tt.key IN ('{"', '".join(TYPES)}')
                  AND fs.status_key = '{status}'
                """
            )
        )
