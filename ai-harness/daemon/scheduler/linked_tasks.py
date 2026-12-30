"""Связанные задачи от ребёнка истории (решение владельца 30.12).

Изыскание, выросшее больше задачи, или выделенную часть работы ребёнок заводит
сам через create_tasks — соседней задачей той же истории. Демон ставит связь
«заблокирована до»: заявитель ждёт её закрытия, автостарт его не берёт, а
вернувшись, он получает итог в контексте (research_context.awaited_results_md).
Не больше LINKED_CAP задач на заявителя — работа не расползается по доске."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Chronicle, Project, Task, TaskRelation, User

from daemon.scheduler.helpers import (
    CHILD_TAGS_TOTAL_LIMIT,
    _chronicle,
    active_child_titles,
    fit_child_title,
    norm_task_title,
    normalize_child_tags,
)

LINKED_PREFIX = "Заведена связанная задача"
LINKED_CAP = 2
FOOTER = (
    "\n\n---\n\n**Связанная задача от {code}.** {code} ждёт её итога: когда эта задача "
    "закроется, её итоговый отчёт и заметки попадут в контекст {code}."
)
WAIT_NOTE = (
    "Твоя задача ждёт связанных задач по связи «заблокирована до»: сдай отчёт — она "
    "вернётся в работу сама, когда они закроются, и получит их итоги в контексте."
)


async def _used(session, requester_id) -> int:
    return (
        await session.execute(
            sa.select(sa.func.count()).where(
                Chronicle.task_id == requester_id, Chronicle.message.startswith(LINKED_PREFIX)
            )
        )
    ).scalar_one()


def _scope(item: dict) -> list[str] | None:
    raw = item.get("file_scope")
    if isinstance(raw, list) and all(isinstance(p, str) and p.strip() for p in raw):
        return [p.strip() for p in raw]
    return None


async def create_linked_tasks(
    maker, task_id, agent_id, items: list, spec_mode: str, cap: int = LINKED_CAP
) -> dict:
    from domain.model.task_spec import check_task_spec
    from domain.model.validators import DomainError
    from usecase.task.create_task import CreateTaskInput, create_task

    created: list[dict] = []
    skipped: list[str] = []
    failed: list[str] = []
    async with maker() as s:
        requester = await s.get(Task, task_id)
        story = await s.get(Task, requester.story_id) if requester and requester.story_id else None
        if story is None:
            raise ValueError("Задача прогона не ребёнок истории")
        project = await s.get(Project, story.project_id)
        agent = await s.get(User, agent_id)
        if project is None or agent is None:
            raise ValueError("Проект истории или агент прогона не найдены")
        req_id, req_code, priority_default = requester.id, requester.code, requester.priority
        story_id, story_code, mnemonic = story.id, story.code, project.mnemonic
        room = max(0, cap - await _used(s, req_id))
        active = await active_child_titles(s, story_id)
        strict = (spec_mode or "strict").strip().lower() == "strict"
        for item in items:
            if not isinstance(item, dict):
                failed.append(f"элемент не объект: {str(item)[:80]}")
                continue
            title = norm_task_title(str(item.get("title") or ""))
            title, desc = fit_child_title(title, str(item.get("description_md") or ""))
            if not title:
                failed.append("пустой title")
                continue
            if title in active:
                skipped.append(title)
                continue
            if len(created) >= room:
                failed.append(
                    f"«{title[:80]}» — лимит связанных задач ({cap}) исчерпан: доведи то, что "
                    "уже вынесено, или опиши потребность в обращении к человеку"
                )
                continue
            tags = normalize_child_tags(item.get("tags"))
            if strict:
                spec = check_task_spec(desc, tags)
                if not spec.ok:
                    failed.append(f"«{title[:80]}» — {spec.message()}")
                    continue
            priority = item.get("priority")
            if priority not in ("low", "medium", "high", "critical"):
                priority = priority_default
            type_key = (
                item.get("type_key") if item.get("type_key") in ("common_task", "bug") else None
            )
            try:
                child = await create_task(
                    s,
                    agent,
                    CreateTaskInput(
                        project_mnemonic=mnemonic,
                        type_key=type_key or "common_task",
                        title=title,
                        priority=priority,
                        author_tag="by_ai",
                        tags=tags,
                        max_tags=CHILD_TAGS_TOTAL_LIMIT,
                        description_md=desc + FOOTER.format(code=req_code),
                        story_code=story_code,
                        file_scope=_scope(item),
                    ),
                )
            except DomainError as err:
                failed.append(f"«{title[:80]}» — {err.message}")
                continue
            s.add(TaskRelation(from_task=req_id, to_task=child.id, kind="blocked_by"))
            s.add(_chronicle(req_id, "agent", f"{LINKED_PREFIX} {child.code} «{title[:120]}»"))
            s.add(
                _chronicle(story_id, "agent", f"{req_code}: заведена связанная задача {child.code}")
            )
            created.append({"code": child.code, "title": title})
            active.add(title)
        await s.commit()
    result: dict = {"created": created, "skipped": skipped, "failed": failed}
    if created:
        result["note"] = WAIT_NOTE
    return result
