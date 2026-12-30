"""Дозор циклов (концепт «печать», 13.12.2026): датчик дыма процессных проблем.

Возврат задачи с верификации (in_review/in_testing/qa_ready → in_progress)
без продуктовой дельты с последнего зачёта — «пустой круг»: работа этапа
повторяется, а продукт не меняется. N пустых кругов подряд (настройка
daemon.loop_watchdog_cycles, по умолчанию 3; 0/off — выключено) — это уже
не задача, а процесс: блокировка LOOP_WATCHDOG и уведомление человеку
(AH-293: семь кругов ревью на APPROVED-коде, владелец узнал случайно).
Продуктовый коммит обнуляет счётчик — круг осмысленный. Разблокировка
человеком обнуляет тоже — направление дано.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

THRESHOLD_SETTING = "daemon.loop_watchdog_cycles"
DEFAULT_THRESHOLD = 3
RULE = "LOOP_WATCHDOG"  # <=16 символов: task.blocked_rule

# чей зачёт сравнивается при возврате со статуса
_STAMP_KIND = {"in_review": "review", "qa_ready": "review", "in_testing": "qa"}


async def _threshold(session: AsyncSession) -> int:
    row = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": THRESHOLD_SETTING}
        )
    ).scalar_one_or_none()
    if row is None:
        return DEFAULT_THRESHOLD
    text = str(row).strip().lower()
    if text in ("0", "off"):
        return 0
    try:
        return max(1, int(text))
    except ValueError:
        return DEFAULT_THRESHOLD


async def watch_rework(session: AsyncSession, task, prev_key: str) -> None:
    """Хук apply_transition: возврат с верификации. Коммитов не делает —
    счётчик/блокировка коммитятся транзакцией вызывающего (commit=False)."""
    from usecase.task.transition import apply_blocked
    from usecase.task.verify_stamp import product_files_since, stamp_valid

    kind = _STAMP_KIND.get(prev_key)
    if kind is None:
        return
    threshold = await _threshold(session)
    if threshold <= 0:
        return
    stamp = await stamp_valid(session, task, kind)
    if stamp is None:
        return  # зачёта нет или он сгорел (продукт менялся) — круг осмысленный
    product = await product_files_since(session, task, stamp.head_commit)
    if product:
        # с зачёта был продуктовый коммит — круг осмысленный, счётчик с нуля
        task.empty_cycles = 0
        return
    task.empty_cycles = (task.empty_cycles or 0) + 1
    if task.empty_cycles < threshold:
        return
    from domain.model.appeal import plural_ru

    reason = (
        f"Задачу {plural_ru(task.empty_cycles, 'раз', 'раза', 'раз')} подряд вернули с "
        "проверки, а код не менялся — значит, спор не о коде: исполнитель и проверяющий "
        "понимают задачу по-разному. Прочитайте последние отчёты ревью и тестирования, "
        "уточните постановку или критерии и верните задачу в работу."
    )
    await apply_blocked(
        session,
        task,
        None,
        reason,
        subject_kind="auto",
        rule_code=RULE,
        commit=False,
    )
