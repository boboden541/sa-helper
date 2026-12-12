"""Рубильник конвейера, состояние конвейера и журнал настроек (ФТ-ah-32/35/49/70; B3).

Состояние конвейера (СТ FNR_17 §4.5.2) собирается ТОЛЬКО из базы — ни одного
обращения к ФС: состояние пути проекта читается как сохранённое (пишет его
демон, 4.2.1), живость демона — по пульсу daemon:heartbeat, счётчики прогонов —
по task_run. Контроллер только парсит вход и возвращает ответ.
"""

from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from domain.pipeline_state import daemon_alive, stop_grace_seconds
from repository.models import AppSetting, Connection, Task, TaskRun, User
from repository.project_queries import project_conveyor_states
from sqlalchemy.ext.asyncio import AsyncSession

# Ключи демона, читаемые одним SELECT (НФТ §4.5.2.6: ≤6 запросов на вызов)
_DAEMON_KEYS = ("daemon.paused", "daemon:heartbeat", "daemon.stop_grace_seconds")


async def status(session: AsyncSession) -> dict:
    """Состояние конвейера (СТ FNR_17 §4.5.2.4): пауза, живость демона, активные
    и останавливающиеся прогоны, предупреждения, состояния проектов.

    РОВНО 5 запросов независимо от числа проектов (НФТ ≤6): (1) параметры демона
    одним SELECT; (2) счёт активных подключений; (3) снапшот состояний всех
    проектов (AH-281, без фильтра архива — архив отфильтровывается в Python);
    (4) активные/останавливающиеся прогоны одним SELECT с двумя агрегатами;
    (5) проекты с запросом на остановку (GROUP BY). Предупреждение пути — одно
    на проект с состоянием missing|readonly вне архива; слово «приостановлен»
    в тексте не употребляется (СТ §4.5.2.4, поле message).
    """
    values = dict(
        (
            await session.execute(
                sa.select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(_DAEMON_KEYS))
            )
        ).all()
    )
    active_connections = (
        await session.execute(
            sa.select(sa.func.count()).select_from(Connection).where(Connection.is_active.is_(True))
        )
    ).scalar_one()
    snapshots = await project_conveyor_states(session)
    active_runs, stopping_runs = (
        await session.execute(
            sa.select(sa.func.count(), sa.func.count(TaskRun.stop_requested_at))
            .select_from(TaskRun)
            .join(User, User.id == TaskRun.agent_id)
            .where(TaskRun.finished_at.is_(None), User.is_chat_bot.is_(False))
        )
    ).one()
    # проекты, у которых есть незавершённые не-чат прогоны с запросом на остановку
    stopping_projects = set(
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

    warnings: list[dict] = []
    if not active_connections:
        warnings.append(
            {
                "kind": "no_active_connection",
                "level": "warn",
                "message": "ИИ-провайдер не подключён: агенты конвейера не запустятся",
                "goto": "#settings/providers",
            }
        )
    active_states = sorted(
        (s for s in snapshots.values() if not s.state.archived), key=lambda s: s.mnemonic
    )
    for snap in active_states:
        if snap.state.path_blocked:  # missing|readonly (СТ §4.5.2.2 п.3)
            warnings.append(
                {
                    "kind": "project_path_unavailable",
                    "level": "danger",
                    "message": f"Путь проекта {snap.mnemonic} недоступен",
                    "goto": "#settings/projects",
                    "project": snap.mnemonic,
                    "techDetail": snap.path_detail,
                }
            )
    return {
        "paused": values.get("daemon.paused") == "true",
        "daemonAlive": daemon_alive(
            values.get("daemon:heartbeat"), now=dt.datetime.now(dt.timezone.utc)
        ),
        "activeRuns": active_runs,
        "stoppingRuns": stopping_runs,
        "pausedProjects": sum(1 for s in active_states if s.state.paused),
        "stopGraceSeconds": stop_grace_seconds(values.get("daemon.stop_grace_seconds")),
        "warnings": warnings,
        "projects": [
            {
                "mnemonic": s.mnemonic,
                "name": s.name,
                "paused": s.state.paused,
                "pathStatus": s.state.path_status,
                "pathDetail": s.path_detail,
                "pathCheckedAt": s.path_checked_at.isoformat() if s.path_checked_at else None,
                "stopping": s.id in stopping_projects,
            }
            for s in active_states
        ],
    }


async def pause(session: AsyncSession, actor: User, *, paused: bool, reason: str | None) -> dict:
    """Пауза конвейера: демон не запускает новых агентов (ФТ-ah-32).

    СТ FNR_17 §4.5.1.2.2: сценарий только ставит/снимает флаг и пишет журнал —
    прогоны НЕ закрывает и резерв НЕ снимает, остановкой агентов занимается
    демон на следующем тике (задачи 4.3.1–4.3.3). Прогоны чат-ботов в счёт
    не идут — Eve работает через API, а не через демон."""
    from domain.model.validators import DomainError
    from repository.models import AppSetting, TaskRun

    # причина длиннее предела — отказ с указанием поля (СТ §4.5.1.2.9, AC-4.5.1.6);
    # DomainError → глобальный обработчик 400 с полем
    if reason is not None and len(reason) > 500:
        raise DomainError("Причина длиннее 500 знаков", field="reason")

    row = (
        await session.execute(sa.select(AppSetting).where(AppSetting.key == "daemon.paused"))
    ).scalar_one_or_none()
    val = "true" if paused else "false"
    if row:
        row.value = val
    else:
        session.add(AppSetting(key="daemon.paused", value=val))
    from usecase.journal.settings_journal import record_and_commit

    # stopRequested: число незавершённых не-чат прогонов, поставленных на
    # остановку; при возобновлении — всегда 0 (решение досье §3.7, AC-4.5.1.2)
    stop_requested = 0
    if paused:
        stop_requested = (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRun)
                .join(User, User.id == TaskRun.agent_id)
                .where(TaskRun.finished_at.is_(None), User.is_chat_bot.is_(False))
            )
        ).scalar_one()
    await record_and_commit(
        session,
        actor.id,
        "flow",
        f"Конвейер {'приостановлен' if paused else 'возобновлён'}: "
        f"{reason or 'причина не указана'}",
        [{"field": "paused", "new": val}],
    )
    return {"ok": True, "paused": paused, "stopRequested": stop_requested}
