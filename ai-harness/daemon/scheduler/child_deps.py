"""Порядок детей истории при создании (решение владельца 25.12.2026, план B-2.2).

AH-384: Планировщик записал в план «основа первой», но связей не завёл —
автостарт взял всех 8 детей за 35 секунд, и интерфейсные задачи переделывали
стили, пока основа меняла их. Поле depends_on у create_tasks (заголовки соседей
по вызову или коды задач) превращается в связь blocked_by: автостарт и отбор
кандидатов демона уже уважают её (launch.py — hard_blocked)."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task, TaskRelation


async def _link_child_dependencies(
    session, pending: list[tuple[str, list[str]]], created: list[dict], failed: list[str]
) -> int:
    """Заводит blocked_by «ребёнок → зависимость». Ссылка — код задачи или
    заголовок ребёнка этого же вызова. Неразрешённое — в failed текстом
    (агент увидит и поправит), созданные дети не откатываются."""
    if not pending:
        return 0
    by_title = {str(c["title"]).strip().lower(): c["code"] for c in created}
    linked = 0
    for child_code, deps in pending:
        child = (
            await session.execute(sa.select(Task).where(Task.code == child_code))
        ).scalar_one_or_none()
        if child is None:
            continue
        for dep in deps:
            ref = dep.strip()
            code = by_title.get(ref.lower()) or ref.upper()
            other = (
                await session.execute(sa.select(Task).where(Task.code == code))
            ).scalar_one_or_none()
            if other is None or other.id == child.id:
                failed.append(
                    f"«{child_code}»: зависимость «{ref[:60]}» не найдена — связь не заведена"
                )
                continue
            exists = (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(TaskRelation)
                    .where(
                        TaskRelation.from_task == child.id,
                        TaskRelation.to_task == other.id,
                        TaskRelation.kind == "blocked_by",
                    )
                )
            ).scalar_one()
            if exists:
                continue
            session.add(TaskRelation(from_task=child.id, to_task=other.id, kind="blocked_by"))
            linked += 1
    if linked:
        await session.flush()
    return linked
