"""Лимит миграций контекста на этап (FNR-21 FR-6.4) и блоки, которые снимает
человек, а не закрытие связей."""

from __future__ import annotations

import sqlalchemy as sa

# Лимиты, дозоры и «нужен человек» закрытием связей не снимаются — иначе блок и
# автоснятие крутятся по кругу. Блоки без правила — ручные блокировки прошлых версий.
LINKS_BLOCK = "LINKS"
AGENT_BLOCK = "AGENT_REPORT"


def auto_unblock_allowed(blocked_rule: str | None) -> bool:
    return blocked_rule is None or blocked_rule == LINKS_BLOCK


async def agent_block_rule(session, task) -> str:
    """Агент встал в блок, пока ждёт открытые связи и не ждёт человека, — блок снимет
    закрытие связей; иначе блок за человеком."""
    from usecase.journal.notifications import has_open_question
    from usecase.task.blockers import open_blocker_count

    if await has_open_question(session, task.id):
        return AGENT_BLOCK
    return LINKS_BLOCK if await open_blocker_count(session, task) else AGENT_BLOCK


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
