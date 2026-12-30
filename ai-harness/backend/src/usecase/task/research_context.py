"""Разделы контекста агента об изыскании и ожидании (0039).

- «Изыскание затянулось» — поручение, когда N прогонов подряд менялись только
  заметки и отчёт: подвести итог, перенести план в чеклист, перейти к правкам
  или вынести изыскание в связанную задачу. Решает агент, а не человек.
- «Итоги задач, которых ты ждал» — закрытые задачи, на которые стоит связь
  «заблокирована до»: итоговый отчёт и где лежат заметки. Ждущая задача
  получает результат изыскания без пересказа и перечитывания с нуля.
"""

from __future__ import annotations

import sqlalchemy as sa
from domain.mirroring.predicates import CHILD_CLOSED
from domain.model.appeal import plural_ru
from repository.models import AppSetting, Chronicle, Task, TaskRelation
from sqlalchemy.ext.asyncio import AsyncSession

DIRECTIVE_KEY = "daemon.notes_streak_directive"
DIRECTIVE_DEFAULT = 3
REPORT_PREFIX = "Отчёт агента:"
_REPORT_MAX = 1500
_AWAITED_MAX = 5


async def _threshold(session: AsyncSession) -> int:
    raw = (
        await session.execute(sa.select(AppSetting.value).where(AppSetting.key == DIRECTIVE_KEY))
    ).scalar_one_or_none()
    try:
        return max(0, int(str(raw).strip())) if raw not in (None, "") else DIRECTIVE_DEFAULT
    except ValueError:
        return DIRECTIVE_DEFAULT


async def research_directive_md(session: AsyncSession, task: Task) -> str | None:
    streak = task.notes_streak or 0
    threshold = await _threshold(session)
    if not threshold or streak < threshold:
        return None
    runs = plural_ru(streak, "прогон", "прогона", "прогонов")
    return (
        "\n## Изыскание затянулось — подведи итог\n"
        f"{runs} подряд ты только изучаешь задачу: менялись заметки и отчёт, а код и "
        "чеклист — нет. В этом прогоне: (1) запиши итог изыскания в досье; (2) перенеси "
        "план в чеклист пунктами; (3) переходи к правкам. Если изыскание оказалось больше "
        "задачи или нужно соседям — вынеси его в связанную задачу (create_tasks): твоя "
        "задача будет ждать её по связи и получит итог в контексте. Если и дальше будут "
        "только заметки — задачу остановят для разбора человеком."
    )


async def awaited_results_md(session: AsyncSession, task: Task) -> str | None:
    rows = (
        await session.execute(
            sa.select(Task.id, Task.code, Task.title, Task.dossier_path)
            .join(TaskRelation, TaskRelation.to_task == Task.id)
            .where(
                TaskRelation.from_task == task.id,
                TaskRelation.kind == "blocked_by",
                Task.status_key.in_(sorted(CHILD_CLOSED)),
            )
            .order_by(Task.updated_at.desc())
            .limit(_AWAITED_MAX)
        )
    ).all()
    if not rows:
        return None
    blocks = []
    for tid, code, title, dossier in rows:
        report = (
            await session.execute(
                sa.select(Chronicle.message)
                .where(Chronicle.task_id == tid, Chronicle.message.startswith(REPORT_PREFIX))
                .order_by(Chronicle.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        text = (report or "").removeprefix(REPORT_PREFIX).strip()
        if len(text) > _REPORT_MAX:
            text = text[:_REPORT_MAX].rsplit(" ", 1)[0] + "…"
        notes = dossier or f".harness/plans/{code}"
        blocks.append(
            f"### {code} «{title}»\n"
            + (text or "(итогового отчёта нет)")
            + f"\n\nЗаметки и материалы: `{notes}`"
        )
    return "\n## Итоги задач, которых ты ждал\n" + "\n\n".join(blocks)
