"""«Ждут вас» (0040): задачи, по которым конвейеру нужен человек, — решение по
остановке, вопрос агента или блок без решения. Блоки, которые снимутся сами
(ждут связанную задачу), сюда не попадают."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task, TaskQuestion
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.task.decision import DECISION, SELF_RESOLVING

_LIMIT = 100


def _line(text: str | None, size: int = 160) -> str:
    first = " ".join((text or "").split())
    for marker in ("**Что случилось.**", "**Что случилось**"):
        first = first.replace(marker, "")
    first = first.strip()
    return first if len(first) <= size else first[: size - 1].rstrip() + "…"


async def waiting_items(session: AsyncSession) -> list[dict]:
    alive = sa.or_(TaskQuestion.expires_at.is_(None), TaskQuestion.expires_at > sa.func.now())
    asked = (
        await session.execute(
            sa.select(Task.code, Task.title, Task.blocked_reason, TaskQuestion)
            .join(TaskQuestion, TaskQuestion.task_id == Task.id)
            .where(
                TaskQuestion.status == "open",
                alive,
                Task.status_key.notin_(("done", "canceled")),
            )
            .order_by(TaskQuestion.created_at)
        )
    ).all()
    items: dict[str, dict] = {}
    for code, title, reason, q in asked:
        if code in items and items[code]["kind"] == DECISION:
            continue
        decision = q.kind == DECISION
        items[code] = {
            "code": code,
            "title": title,
            "kind": DECISION if decision else ("command" if q.kind == "command" else "question"),
            "line": _line(reason if decision and reason else q.question),
            "since": q.created_at.isoformat(),
        }
    blocked = (
        await session.execute(
            sa.select(Task.code, Task.title, Task.blocked_reason, Task.updated_at).where(
                Task.status_key == "blocked",
                sa.or_(Task.blocked_rule.is_(None), Task.blocked_rule.notin_(SELF_RESOLVING)),
            )
        )
    ).all()
    for code, title, reason, at in blocked:
        if code in items:
            continue
        items[code] = {
            "code": code,
            "title": title,
            "kind": "blocked",
            "line": _line(reason) or "Задача заблокирована",
            "since": at.isoformat() if at else None,
        }
    return sorted(items.values(), key=lambda i: i["since"] or "")[:_LIMIT]
