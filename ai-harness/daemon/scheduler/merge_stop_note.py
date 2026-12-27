"""Остановка вливания с готовым текстом (СТ FNR-22 4.2.4, UI 5.4): исключение
защиты вливания несёт note — «Вливание остановлено: …» с перечнем и поручением.
Текст уходит в комментарий (контекст следующих прогонов), хронику задачи
(маркер блока «Остановленное вливание», usecase/task/merge_guard_note.py) и
хронику истории первой строкой."""

from __future__ import annotations

from daemon.scheduler.helpers import _chronicle


async def note_merge_stop(session, task, agent, note: str) -> str:
    from repository.models import TaskComment

    session.add(_chronicle(task.id, "MERGE_GUARD", note[:4000]))
    if task.story_id:
        head = note.split("\n", 1)[0]
        session.add(_chronicle(task.story_id, "MERGE_GUARD", f"{task.code}: {head}"[:4000]))
    if agent is not None:
        session.add(TaskComment(task_id=task.id, author_id=agent.id, body=note[:4000]))
    head = note.split("\n", 1)[0].rstrip(".")
    return f"{head}. Перечень — в комментарии и хронике задачи."
