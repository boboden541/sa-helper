"""Лимит миграций контекста на этап (FNR-21 FR-6.4) и блоки, которые снимает
человек, а не закрытие связей."""

from __future__ import annotations

import sqlalchemy as sa
from domain.mirroring.predicates import MANUAL_BLOCK

# блоки лимитов и дозоров: закрытие блокеров-связей их не снимает (AUTO_UNBLOCK
# снимал MIGRATION_LIMIT у AH-488, лимит блокировал снова — 6362 записи хроники
# за 3 ч, 29.12.2026)
HUMAN_BLOCK_RULES = frozenset(
    {"MIGRATION_LIMIT", "RUN_LIMIT", "LOOP_WATCHDOG", "CHECK_FAIL", "NO_PROGRESS", "BUDGET"}
    | {MANUAL_BLOCK}
)


async def stage_migrations(session, task) -> int:
    """Миграции контекста на текущем этапе после последнего выхода из блока:
    человек снял блок — счёт с нуля, как у лимита прогонов."""
    return (
        await session.execute(
            sa.text(
                "SELECT count(*) FROM task_run WHERE task_id = :t AND status_key = :sk "
                "AND reason_code = 'context_migration' "
                "AND (CAST(:reset AS timestamptz) IS NULL OR started_at > :reset)"
            ),
            {"t": str(task.id), "sk": task.status_key, "reset": task.runs_reset_at},
        )
    ).scalar_one()
