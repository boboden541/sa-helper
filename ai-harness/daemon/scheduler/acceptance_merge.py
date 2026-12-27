"""Вливание детей истории и проверки приёмки (СТ FNR-22 4.2.4 п.4).

- ребёнок, кроме задачи приёмки, не может влить правку `.harness/acceptance/`
  (замороженные пути защиты вливания, infrastructure/git/frozen_paths.py);
- вливание задачи приёмки, меняющее уже заведённые проверки, — это возврат
  задачи приёмки: запись в хронику истории.
"""

from __future__ import annotations

from dataclasses import replace

from daemon.acceptance import ACCEPTANCE_FILE, ACCEPTANCE_ROOT, acceptance_dir
from daemon.scheduler.acceptance_checks import is_acceptance_task
from daemon.scheduler.helpers import _chronicle


async def acceptance_freeze(session, task, guard):
    """Защита вливания ребёнка: каталог приёмки заморожен для всех, кроме
    задачи приёмки (её правки проверок — по постановке)."""
    if guard is None or await is_acceptance_task(session, task.id):
        return guard
    return replace(guard, frozen_paths=(ACCEPTANCE_ROOT + "/",))


async def note_acceptance_merge(session, task, story, root: str, merge_commit: str) -> None:
    """Хроника истории: задача приёмки завела или изменила проверки."""
    if not merge_commit or not await is_acceptance_task(session, task.id):
        return
    from pathlib import Path

    from infrastructure.git.worktree import GitError, _git

    prefix = acceptance_dir(story.code)
    try:
        changed = await _git(
            ["diff", "--name-only", f"{merge_commit}^1", merge_commit, "--", prefix],
            cwd=Path(root),
        )
    except GitError:
        return
    files = [f.strip() for f in changed.splitlines() if f.strip()]
    if not files:
        return
    try:
        decl = f"{merge_commit}^1:{prefix}/{ACCEPTANCE_FILE}"
        await _git(["cat-file", "-e", decl], cwd=Path(root))
        existed = True
    except GitError:
        existed = False
    listing = ", ".join(files[:8]) + (f" и ещё {len(files) - 8}" if len(files) > 8 else "")
    if existed:
        msg = f"Проверки приёмки изменены возвратом задачи {task.code}: {listing}"
    else:
        msg = f"Проверки приёмки истории заведены задачей {task.code} (файлов {len(files)})"
    session.add(_chronicle(story.id, "ACCEPTANCE", msg))
