"""Открытые жёсткие связи blocked_by (СТ FNR-22 4.2.3).

Связь между детьми одной истории снимается по факту вливания предшественника в
ветку истории (task_branch.merged_at), а не по его статусу: основа, влитая
последней, оставила задачи экранов на старых стилях (AH-384). Отменённый
предшественник детей той же истории не разблокирует — нужна перепланировка.
Вне истории правило прежнее: блокер открыт, пока не «Готово» и не «Отменено».
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from repository.models import Tag, Task, TaskBranch, TaskRelation, TaskTag
from sqlalchemy.ext.asyncio import AsyncSession

# задача догона базы (СТ FNR-22 4.6.1): её отмена снимает связь — дети не
# должны навсегда ждать отменённого догона
SYNC_TAG = "base-sync"
CANCELED_REASON = "отменена — предшественник отменён, нужна перепланировка"
NOT_MERGED_REASON = "в «Готово», но не влита в ветку истории"
OPEN_REASON = "не закрыта"


@dataclass(frozen=True)
class OpenBlocker:
    code: str
    title: str
    reason: str


def blocker_reason(
    status_key: str,
    same_story: bool,
    has_branch: bool,
    merged: bool,
    releases_on_cancel: bool = False,
) -> str | None:
    """Причина, по которой связь ещё держит; None — связь снята."""
    if status_key not in ("done", "canceled"):
        return OPEN_REASON
    if not same_story:
        return None
    if status_key == "canceled":
        return None if releases_on_cancel else CANCELED_REASON
    # «Готово» без ветки — работа без кода (документы, корень не git): вливать нечего
    if has_branch and not merged:
        return NOT_MERGED_REASON
    return None


async def open_blockers(session: AsyncSession, task: Task) -> list[OpenBlocker]:
    rows = (
        await session.execute(
            sa.select(
                Task.code,
                Task.title,
                Task.status_key,
                Task.story_id,
                TaskBranch.id,
                TaskBranch.merged_at,
                sa.exists()
                .where(TaskTag.task_id == Task.id, TaskTag.tag_id == Tag.id, Tag.label == SYNC_TAG)
                .label("is_sync"),
            )
            .join(TaskRelation, TaskRelation.to_task == Task.id)
            .outerjoin(TaskBranch, TaskBranch.task_id == Task.id)
            .where(TaskRelation.from_task == task.id, TaskRelation.kind == "blocked_by")
            .order_by(Task.code)
        )
    ).all()
    out: list[OpenBlocker] = []
    for code, title, status, story_id, tb_id, merged_at, is_sync in rows:
        same_story = task.story_id is not None and story_id == task.story_id
        reason = blocker_reason(
            status, same_story, tb_id is not None, merged_at is not None, bool(is_sync)
        )
        if reason:
            out.append(OpenBlocker(code, title, reason))
    return out


async def open_blocker_count(session: AsyncSession, task: Task) -> int:
    return len(await open_blockers(session, task))
