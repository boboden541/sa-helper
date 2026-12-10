"""Рубильник конвейера и глобальные предупреждения (ФТ-ah-32/35/49/70, B3).

Логика перенесена из контроллера settings (расщепление B1) без изменений
поведения: контроллер только парсит вход и возвращает ответ.
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import User
from sqlalchemy.ext.asyncio import AsyncSession


async def status(session: AsyncSession) -> dict:
    """Глобальные предупреждения конвейера (warnbar, ФТ-ah-35/49/70)."""
    import os

    warnings: list[dict] = []
    no_active = (
        await session.execute(sa.text("SELECT count(*) FROM connection WHERE is_active"))
    ).scalar_one()
    if not no_active:
        warnings.append(
            {
                "level": "warn",
                "message": "ИИ-провайдер не подключён: агенты конвейера не запустятся",
                "goto": "#settings/providers",
            }
        )
    broken = (
        (await session.execute(sa.text("SELECT mnemonic FROM project WHERE is_archived = false")))
        .scalars()
        .all()
    )
    from infrastructure.paths import host_to_container

    for mnemonic in broken:
        row = (
            await session.execute(
                sa.text("SELECT path FROM project WHERE mnemonic = :m"), {"m": mnemonic}
            )
        ).scalar_one_or_none()
        real = host_to_container(row) if row else None
        if real and not (os.path.isdir(real) and os.access(real, os.W_OK)):
            warnings.append(
                {
                    "level": "danger",
                    "message": f"Путь проекта {mnemonic} недоступен: конвейер приостановлен",
                    "goto": "#settings/projects",
                }
            )
    paused = (
        await session.execute(sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'"))
    ).scalar_one_or_none()
    return {"warnings": warnings, "paused": paused == "true"}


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
