"""Единая точка запроса «состояние конвейера всех проектов» (СТ FNR_17 §4.1.2).

РОВНО один SELECT по всем проектам — БЕЗ фильтра архива: архивные нужны отбору
кандидатов в тике (4.2.2), у них тоже замораживается автоматика. Только база:
ни одного обращения к ФС — состояние пути читается как сохранённое (пишет его
демон, задача 4.2.1); глобальная пауза daemon.paused в расчёт не входит — демон
проверяет её отдельно (daemon/scheduler/launch.py). Расчёт причин блокировки —
domain.pipeline_state, чтобы фронт и демон не расходились.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from domain.pipeline_state import ProjectConveyorSnapshot, project_conveyor_state
from sqlalchemy.ext.asyncio import AsyncSession

from repository.models import Project


async def project_conveyor_states(
    session: AsyncSession,
) -> dict[uuid.UUID, ProjectConveyorSnapshot]:
    """Состояние конвейера всех проектов одним запросом (без фильтра архива).

    Возвращает словарь по id проекта: идентичность + рассчитанное состояние
    (paused/archived/path_status/blocked/причины в порядке «пауза, архив, путь»).
    """
    rows = (
        await session.execute(
            sa.select(
                Project.id,
                Project.mnemonic,
                Project.name,
                Project.is_archived,
                Project.paused,
                Project.path_status,
                Project.path_checked_at,
                Project.path_detail,
            )
        )
    ).all()
    return {
        row.id: ProjectConveyorSnapshot(
            id=row.id,
            mnemonic=row.mnemonic,
            name=row.name,
            state=project_conveyor_state(
                paused=row.paused, is_archived=row.is_archived, path_status=row.path_status
            ),
            path_checked_at=row.path_checked_at,
            path_detail=row.path_detail,
        )
        for row in rows
    }


async def stopping_project_ids(session: AsyncSession) -> set[uuid.UUID]:
    """Проекты с остановкой в ходе (СТ FNR_17 §5.2.1): есть незавершённый
    не-чат прогон с запросом на остановку. Один запрос на все проекты —
    источник истины один для ответа 4.5.2 (pipeline.status) и для снапшота
    потока событий (AH-295): значок остановки в строке проекта и поле
    stoppingRuns не должны расходиться.
    """
    from repository.models import Task, TaskRun, User

    return set(
        (
            await session.execute(
                sa.select(Task.project_id)
                .select_from(TaskRun)
                .join(Task, Task.id == TaskRun.task_id)
                .join(User, User.id == TaskRun.agent_id)
                .where(
                    TaskRun.finished_at.is_(None),
                    TaskRun.stop_requested_at.is_not(None),
                    User.is_chat_bot.is_(False),
                )
                .group_by(Task.project_id)
            )
        ).scalars()
    )
