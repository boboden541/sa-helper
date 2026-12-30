"""Заявка на исправление проверок приёмки от ребёнка истории (FNR-22 4.2.4).

Исполнитель, нашедший дефекты в проверках приёмки, сам их править не может
(проверку составляет не тот, кого она судит), а задачи раньше создавала только
история: AH-488 спросила человека, получила «завести задачу приёмки» — и не
смогла (29.12.2026). Теперь create_tasks у ребёнка истории заводит одну
задачу с тегом acceptance рядом с ним (её ведёт подготовщик приёмки), а сам
заявитель ждёт её вливания связью blocked_by."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import FlowStatus, Project, Tag, Task, TaskRelation, TaskTag, User

from daemon.scheduler.helpers import (
    CHILD_TAGS_TOTAL_LIMIT,
    _chronicle,
    fit_child_title,
    norm_task_title,
    normalize_child_tags,
)

ACCEPTANCE_TAG = "acceptance"
ONLY_REQUEST = (
    "Заявка на исправление проверок приёмки — отдельным вызовом create_tasks: один "
    "элемент с тегом acceptance, перечень дефектов со ссылками на эталон. Связанные "
    "задачи (изыскание, выделенная часть работы) — другим вызовом, без этого тега"
)
INDEPENDENCE = (
    "\n\n---\n\n**Заявка от {code}.** Заявитель судим этими проверками: каждый пункт "
    "проверь по эталону сам, его файлы применяй только после собственной сверки. "
    "Меняются только проверки приёмки истории ({scope})."
)


async def _open_acceptance_task(session, story_id, exclude_id) -> Task | None:
    """Незакрытая задача приёмки истории — новая заявка дописывается в неё."""
    return (
        await session.execute(
            sa.select(Task)
            .join(TaskTag, TaskTag.task_id == Task.id)
            .join(Tag, Tag.id == TaskTag.tag_id)
            .outerjoin(
                FlowStatus,
                sa.and_(
                    FlowStatus.flow_version_id == Task.flow_version_id,
                    FlowStatus.status_key == Task.status_key,
                ),
            )
            .where(
                Task.story_id == story_id,
                Task.id != exclude_id,
                sa.func.lower(Tag.label) == ACCEPTANCE_TAG,
                Task.status_key.notin_(("done", "canceled")),
                sa.func.coalesce(FlowStatus.is_terminal, False).is_(False),
            )
            .order_by(Task.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _wait_for(session, requester_id, target_id) -> None:
    exists = (
        await session.execute(
            sa.select(TaskRelation.id).where(
                TaskRelation.from_task == requester_id,
                TaskRelation.to_task == target_id,
                TaskRelation.kind == "blocked_by",
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        session.add(TaskRelation(from_task=requester_id, to_task=target_id, kind="blocked_by"))


async def create_acceptance_request(maker, task_id, agent_id, items: list, spec_mode: str) -> dict:
    from domain.model.task_spec import check_task_spec
    from domain.model.validators import DomainError
    from usecase.task.create_task import CreateTaskInput, create_task

    dicts = [i for i in items if isinstance(i, dict)]
    tags = normalize_child_tags(dicts[0].get("tags")) if len(dicts) == 1 else []
    if len(items) != 1 or len(dicts) != 1 or ACCEPTANCE_TAG not in tags:
        raise ValueError(ONLY_REQUEST)
    item = dicts[0]
    async with maker() as s:
        requester = await s.get(Task, task_id)
        story = await s.get(Task, requester.story_id) if requester.story_id else None
        if story is None:
            raise ValueError("Задача прогона не история и не ребёнок истории")
        project = await s.get(Project, story.project_id)
        agent = await s.get(User, agent_id)
        if project is None or agent is None:
            raise ValueError("Проект истории или агент прогона не найдены")
        req_id, req_code, story_id, story_code = requester.id, requester.code, story.id, story.code
        scope = f".harness/acceptance/{story_code}/**"
        title = norm_task_title(str(item.get("title") or ""))
        title, desc = fit_child_title(title, str(item.get("description_md") or ""))
        if not title:
            raise ValueError("пустой title заявки")
        existing = await _open_acceptance_task(s, story_id, req_id)
        if existing is not None:
            await _wait_for(s, req_id, existing.id)
            addition = INDEPENDENCE.format(code=req_code, scope=scope) + "\n\n" + desc
            existing.description_md = (existing.description_md or "") + addition
            note = f"Заявка {req_code} на исправление проверок приёмки дописана в {existing.code}"
            s.add(_chronicle(existing.id, "agent", f"{note}: «{title[:120]}»"))
            s.add(_chronicle(req_id, "agent", f"{note}; задача ждёт её вливания"))
            code = existing.code
            await s.commit()
            return {"created": [], "linked": code, "skipped": [], "failed": []}
        if (spec_mode or "strict").strip().lower() == "strict":
            spec = check_task_spec(desc, tags)
            if not spec.ok:
                return {
                    "created": [],
                    "skipped": [],
                    "failed": [f"«{title[:80]}» — {spec.message()}"],
                }
        try:
            child = await create_task(
                s,
                agent,
                CreateTaskInput(
                    project_mnemonic=project.mnemonic,
                    type_key="common_task",
                    title=title,
                    priority="high",
                    author_tag="by_ai",
                    tags=tags,
                    max_tags=CHILD_TAGS_TOTAL_LIMIT,
                    description_md=desc + INDEPENDENCE.format(code=req_code, scope=scope),
                    story_code=story_code,
                    file_scope=[scope],
                ),
            )
        except DomainError as err:
            return {"created": [], "skipped": [], "failed": [f"«{title[:80]}» — {err.message}"]}
        await _wait_for(s, req_id, child.id)
        s.add(
            _chronicle(
                story_id,
                "agent",
                f"{req_code}: заявка на исправление проверок приёмки — задача {child.code}",
            )
        )
        s.add(
            _chronicle(
                req_id,
                "agent",
                f"Заведена задача исправления проверок приёмки {child.code}; "
                "задача ждёт её вливания",
            )
        )
        code = child.code
        await s.commit()
    return {"created": [{"code": code, "title": title}], "skipped": [], "failed": []}
