"""Резолв ссылок на результаты проверок в доказательствах (FNR-22 4.1.5).

«check:<пачка>[/<проверка>]» — пачка программных проверок (префикс id пачки,
не короче 4 знаков): существует, принадлежит задаче, её истории или детям
истории; без id проверки — вся пачка зелёная, с id — эта проверка пройдена.
«artifact:<вид>/v<N>» — артефакт этапа той же принадлежности существует.
Красный результат — расхождение, а не подтверждение.
"""

from __future__ import annotations

import sqlalchemy as sa
from domain.verification.citations import RefCheck, parse_record_ref
from repository.models import Task, TaskArtifact, TaskCheck
from sqlalchemy.ext.asyncio import AsyncSession


async def owner_ids(session: AsyncSession, task: Task) -> list:
    """Задача, её история и (у истории) её дети — круг, чьи результаты можно цитировать."""
    ids = [task.id]
    if getattr(task, "story_id", None):
        ids.append(task.story_id)
    children = (await session.execute(sa.select(Task.id).where(Task.story_id == task.id))).scalars()
    ids.extend(children)
    return ids


async def _check_ref(session: AsyncSession, owners: list, parsed: dict) -> RefCheck:
    ref, prefix = parsed["ref"], parsed["batch"]
    batches = (
        (
            await session.execute(
                sa.select(TaskCheck.batch_id)
                .where(
                    TaskCheck.task_id.in_(owners),
                    sa.cast(TaskCheck.batch_id, sa.String).like(f"{prefix}%"),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not batches:
        return RefCheck(ref=ref, ok=False, detail="пачка проверок не найдена у задачи и истории")
    if len(batches) > 1:
        return RefCheck(ref=ref, ok=False, detail="префикс пачки неоднозначен — дай длиннее")
    rows = (
        await session.execute(
            sa.select(TaskCheck.check, TaskCheck.passed, TaskCheck.unknowns).where(
                TaskCheck.batch_id == batches[0]
            )
        )
    ).all()
    if parsed["check"]:
        rows = [r for r in rows if r[0] == parsed["check"]]
        if not rows:
            return RefCheck(ref=ref, ok=False, detail=f"в пачке нет проверки {parsed['check']}")
    failed = [c for c, passed, unknowns in rows if not passed or unknowns]
    if failed:
        return RefCheck(ref=ref, ok=False, detail="не пройдено: " + ", ".join(failed[:5]))
    return RefCheck(ref=ref, ok=True)


async def _artifact_ref(session: AsyncSession, owners: list, parsed: dict) -> RefCheck:
    found = (
        await session.execute(
            sa.select(TaskArtifact.id)
            .where(
                TaskArtifact.task_id.in_(owners),
                TaskArtifact.kind == parsed["artifact_kind"],
                TaskArtifact.version == parsed["version"],
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if found is None:
        return RefCheck(ref=parsed["ref"], ok=False, detail="артефакт не найден")
    return RefCheck(ref=parsed["ref"], ok=True)


async def resolve_record_refs(session: AsyncSession, task: Task, refs: list[str]) -> dict:
    """{ссылка: RefCheck} для verify_claims(records=...)."""
    if not refs:
        return {}
    owners = await owner_ids(session, task)
    out: dict = {}
    for raw in refs:
        parsed = parse_record_ref(raw)
        if parsed is None or parsed["ref"] in out:
            continue
        if parsed["kind"] == "check":
            out[parsed["ref"]] = await _check_ref(session, owners, parsed)
        else:
            out[parsed["ref"]] = await _artifact_ref(session, owners, parsed)
    return out
