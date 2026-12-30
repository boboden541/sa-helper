"""Предохранитель обрывов по тишине модели (timeout_idle).

Тишина модели — сбой среды: попытку не списывает (ATTEMPT_FREE_OUTCOMES). Но
бесплатный повтор без счётчика превращается в бесконечный круг, если тишина не
случайна: N таких обрывов подряд на одном статусе — блокировка с уведомлением.
"""

from __future__ import annotations

import sqlalchemy as sa
from domain.model.appeal import plural_ru

IDLE_LIMIT_RULE = "IDLE_LIMIT"


def idle_limit(cfg) -> int:
    try:
        return max(0, int(str(cfg.get("daemon.idle_timeout_limit") or "0").strip()))
    except ValueError:
        return 0


async def idle_streak(session, task, limit: int) -> int:
    """Сколько последних завершённых прогонов этапа подряд оборваны тишиной модели
    (после последнего выхода из блока — человек разобрался, счёт с нуля)."""
    codes = (
        (
            await session.execute(
                sa.text(
                    "SELECT reason_code FROM task_run WHERE task_id = :t AND status_key = :sk "
                    "AND finished_at IS NOT NULL "
                    "AND (CAST(:reset AS timestamptz) IS NULL OR started_at > :reset) "
                    "ORDER BY started_at DESC LIMIT :n"
                ),
                {"t": str(task.id), "sk": task.status_key, "reset": task.runs_reset_at, "n": limit},
            )
        )
        .scalars()
        .all()
    )
    streak = 0
    for code in codes:
        if code != "timeout_idle":
            break
        streak += 1
    return streak


async def block_idle_loop(session, task, cfg) -> bool:
    """True — задача заблокирована предохранителем, запускать её нельзя."""
    limit = idle_limit(cfg)
    if not limit:
        return False
    streak = await idle_streak(session, task, limit)
    if streak < limit:
        return False
    from usecase.journal.notifications import raise_event
    from usecase.task.transition import apply_blocked

    await apply_blocked(
        session,
        task,
        None,
        f"Модель замолкала посреди работы {plural_ru(streak, 'раз', 'раза', 'раз')} подряд, "
        "и конвейер останавливал прогоны по таймауту. Скорее всего, сбоит провайдер модели "
        "или ей не по силам объём задачи. Проверьте подключение модели и ленту прогонов, "
        "затем верните задачу в работу — счёт обнулится.",
        subject_kind="auto",
        rule_code=IDLE_LIMIT_RULE,
    )
    await raise_event(
        session,
        task.code,
        "idle_timeout_limit",
        f"Задача {task.code}: модель замолкала {plural_ru(streak, 'раз', 'раза', 'раз')} "
        "подряд — нужен человек",
    )
    await session.commit()
    return True
