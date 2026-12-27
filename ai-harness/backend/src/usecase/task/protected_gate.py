"""Гейт готовности истории к PR (СТ FNR-22 4.6.6 п.4): ветка истории,
удаляющая относительно базы защищённые файлы (по умолчанию .claude/**), не
переходит в «Готово» — PR с удалёнными правилами агентов не появится.
Задуманное удаление — строка «Удаляет: <путь>» в постановке истории или
её задачи."""

from __future__ import annotations

import logging
from pathlib import Path

import sqlalchemy as sa
from infrastructure.git.protected_paths import (
    SETTING_KEY,
    allowed_deletions,
    deleted_protected,
    parse_patterns,
)
from infrastructure.git.worktree import GitError
from repository.models import Task
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("daemon.git")


async def story_protected_deletions(session: AsyncSession, story: Task) -> tuple[str, ...]:
    """Защищённые файлы, которые ветка истории удаляет относительно базы.
    Нет ветки, репозитория или git — пусто: удаление не установлено."""
    from infrastructure.git.branches import branch_exists

    from usecase.task.git_refs import task_git_refs

    try:
        refs = await task_git_refs(session, story)
        if refs is None or not await branch_exists(Path(refs.root), refs.branch):
            return ()
        raw = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": SETTING_KEY}
            )
        ).scalar_one_or_none()
        texts = [story.description_md] + list(
            (
                await session.execute(
                    sa.select(Task.description_md).where(Task.story_id == story.id)
                )
            ).scalars()
        )
        paths = await deleted_protected(
            Path(refs.root), refs.base, refs.branch, parse_patterns(raw), allowed_deletions(*texts)
        )
    except (GitError, OSError):
        log.info("проверка защищённых путей истории %s не выполнена", story.code, exc_info=True)
        return ()
    return tuple(paths)
