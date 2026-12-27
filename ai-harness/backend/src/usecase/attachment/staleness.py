"""Недействительность пачек по версиям вложений (СТ FNR-22 4.3.1 п.8, 4.1.3):
проверка прошла по версии вложения, записанной в task_check.artifacts; новая
версия (в частности эталона) делает такой результат недействительным."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import TaskCheck
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.attachment.refs import AttRef, current_attachment_refs


def stale_attachment_versions(artifacts: dict | None, refs: dict[str, AttRef]) -> list[str]:
    """Расхождения «по какой версии прошла» с текущими версиями; [] — актуально."""
    recorded = (artifacts or {}).get("attachments") or {}
    out: list[str] = []
    for name, version in sorted(recorded.items()):
        ref = refs.get(name)
        if ref is None:
            out.append(f"{name}: v{version} → убрано")
        elif ref.version != version:
            out.append(f"{name}: v{version} → v{ref.version}")
    return out


async def stale_check_ids(session: AsyncSession, task) -> set[str]:
    """Проверки последней пачки задачи, прошедшие по прежним версиям вложений."""
    latest = (
        await session.execute(
            sa.select(TaskCheck.batch_id)
            .where(TaskCheck.task_id == task.id)
            .order_by(TaskCheck.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return set()
    rows = (
        await session.execute(
            sa.select(TaskCheck.check, TaskCheck.artifacts).where(
                TaskCheck.task_id == task.id,
                TaskCheck.batch_id == latest,
                TaskCheck.artifacts.is_not(None),
            )
        )
    ).all()
    if not rows:
        return set()
    refs = await current_attachment_refs(session, task)
    return {r.check for r in rows if stale_attachment_versions(r.artifacts, refs)}
