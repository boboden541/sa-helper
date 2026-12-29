"""Контракт уведомлений «система ждёт человека» (ФТ-ah-45): 10 событий.

Создание — событийное (из юзкейсов, порождающих состояние); снятие —
резолвер состояний после перехода и на тике демона. Частичный UNIQUE
(code,event_key) WHERE resolved_at IS NULL делает создание идемпотентным.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from repository.models import Notification, Task
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

EVENT_KEYS = {
    "pending_moderation": "Задача ждёт модерации",
    "blocked": "Задача заблокирована",
    "cycle_not_converging": "Цикл доработки не сходится",
    "merge_conflict": "Конфликт слияния",
    "provider_or_path_down": "Провайдер или путь проекта недоступны",
    "no_agent_on_status": "На статусе нет назначенного агента",
    "waiting_review": "Задача ждёт ревью",
    "waiting_testing": "Задача ждёт тестирования",
    "story_on_psi": "История на прогоне ПСИ",
    "task_closed": "Задача закрыта",
    "agent_question": "Агент ждёт ответа человека",  # вопрос посреди прогона (0021)
    "orphan_clone_resources": "Дозор: незарегистрированные клон-ресурсы",  # FNR-20 4.2.1
    # решение владельца 25.12: утренняя сводка вместо ночных вопросов
    "daily_digest": "Сводка конвейера за сутки",
    # 26.12.2026: дети истории стоят без прогонов и переходов дольше порога
    "story_stalled": "История стоит",
    # FNR-22 4.2.5: дети закрыты, а пакет приёмки истории красный
    "story_pack_red": "Пакет приёмки истории красный",
}


async def raise_event(
    session: AsyncSession, code: str, event_key: str, message: str, tech_detail: str | None = None
) -> None:
    """Идемпотентно поднимает уведомление (повтор — no-op по частичному UNIQUE)."""
    stmt = (
        pg_insert(Notification)
        .values(code=code, event_key=event_key, message=message, tech_detail=tech_detail)
        .on_conflict_do_nothing(
            index_elements=["code", "event_key"], index_where=sa.text("resolved_at IS NULL")
        )
    )
    await session.execute(stmt)


async def resolve(
    session: AsyncSession,
    code: str,
    event_keys: list[str] | None = None,
    exclude: list[str] | None = None,
) -> int:
    query = sa.update(Notification).where(
        Notification.code == code, Notification.resolved_at.is_(None)
    )
    if event_keys:
        query = query.where(Notification.event_key.in_(event_keys))
    if exclude:
        query = query.where(Notification.event_key.notin_(exclude))
    result = await session.execute(query.values(resolved_at=sa.func.now()))
    return result.rowcount or 0


async def list_open(session: AsyncSession, limit: int = 100) -> list[dict]:
    rows = (
        (
            await session.execute(
                sa.select(Notification)
                .where(
                    Notification.resolved_at.is_(None),
                    # «Задача закрыта» — FYI после финального перехода: резолвить
                    # её нечему (переходов больше нет), в колоколе только шум
                    Notification.event_key != "task_closed",
                )
                .order_by(Notification.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": str(n.id),
            "code": n.code,
            "eventKey": n.event_key,
            "message": n.message,
            "techDetail": n.tech_detail,
            "at": n.created_at.isoformat(),
        }
        for n in rows
    ]


async def _has_open_question(session: AsyncSession, task_id) -> bool:
    from repository.models import TaskQuestion

    alive = sa.or_(TaskQuestion.expires_at.is_(None), TaskQuestion.expires_at > sa.func.now())
    count = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(TaskQuestion)
            .where(TaskQuestion.task_id == task_id, TaskQuestion.status == "open", alive)
        )
    ).scalar_one()
    return bool(count)


async def resolve_one(session: AsyncSession, notification_id: uuid.UUID) -> bool:
    """Человек обработал уведомление (клик в колоколе) — снимает вручную."""
    result = await session.execute(
        sa.update(Notification)
        .where(Notification.id == notification_id, Notification.resolved_at.is_(None))
        .values(resolved_at=sa.func.now())
    )
    return bool(result.rowcount)


async def on_transition(session: AsyncSession, task: Task, to: str) -> None:
    """Резолвер состояний при переходе; поднятие «ждёт человека» на рабочих статусах."""
    # состояние ушло — открытые по этой задаче уведомления снимаются; вопрос
    # агента живёт, пока не отвечен: переход его не отменяет (вопрос AH-488 снят
    # автопереходами через 8 минут — человек его не увидел, 29.12.2026)
    keep = ["agent_question"] if await _has_open_question(session, task.id) else []
    await resolve(session, task.code, exclude=keep)
    if to == "blocked":
        await raise_event(
            session,
            task.code,
            "blocked",
            f"Задача {task.code} заблокирована: {task.blocked_reason or 'требуется человек'}",
            tech_detail=task.blocked_reason,
        )
    elif to == "in_review":
        await raise_event(session, task.code, "waiting_review", f"Задача {task.code} ждёт ревью")
    elif to == "in_testing":
        type_key = (
            await session.execute(
                sa.text("SELECT key FROM task_type WHERE id = :i"), {"i": str(task.task_type_id)}
            )
        ).scalar_one()
        if type_key == "story":
            await raise_event(
                session,
                task.code,
                "story_on_psi",
                f"История {task.code} на сквозном тестировании и прогоне ПСИ",
            )
        else:
            await raise_event(
                session, task.code, "waiting_testing", f"Задача {task.code} ждёт тестирования"
            )
    elif to in ("done", "canceled"):
        await raise_event(session, task.code, "task_closed", f"Задача {task.code} закрыта ({to})")
