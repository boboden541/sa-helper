"""Блок контекста «Остановленное вливание» (СТ FNR-22 4.1.2 п. 6): перечень
удаляемой сданной работы соседей доходит до разработчика и ревьюера следующей
попытки, пока задача не влилась успешно (комментарии вытесняются новыми)."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Chronicle, Task, TaskBranch
from sqlalchemy.ext.asyncio import AsyncSession

STOP_MARKER = "Вливание остановлено:"


async def stopped_merge_block(session: AsyncSession, task: Task) -> str | None:
    row = (
        await session.execute(
            sa.select(Chronicle.message, Chronicle.created_at)
            .where(
                Chronicle.task_id == task.id,
                Chronicle.rule_code == "MERGE_GUARD",
                Chronicle.message.startswith(STOP_MARKER),
            )
            .order_by(Chronicle.created_at.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    merged_at = (
        await session.execute(sa.select(TaskBranch.merged_at).where(TaskBranch.task_id == task.id))
    ).scalar_one_or_none()
    if merged_at is not None and merged_at >= row.created_at:
        return None
    return (
        "\n## Остановленное вливание (последняя попытка) — устрани до перехода\n"
        + row.message[:3500]
    )
