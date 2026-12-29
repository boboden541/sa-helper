"""Лимит миграций контекста на этап (FNR-21 FR-6.4) и блоки, которые снимает
человек, а не закрытие связей."""

from __future__ import annotations

import sqlalchemy as sa

# AUTO_UNBLOCK снимает только блок по связям: ни лимиты и дозоры (AH-488 крутилась
# MIGRATION_LIMIT ↔ AUTO_UNBLOCK, 6362 записи), ни самоблок агента «нужен человек»
# (AGENT_REPORT снимался за 2 с вместе с уведомлением о вопросе, 29.12.2026) не
# снимаются закрытием связей. Блоки без правила — наследие ручных блокировок.
LINK_BLOCK_RULES = frozenset({"LINKS"})


def auto_unblock_allowed(blocked_rule: str | None) -> bool:
    return blocked_rule is None or blocked_rule in LINK_BLOCK_RULES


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
