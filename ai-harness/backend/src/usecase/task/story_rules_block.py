"""Блок контекста «Правила истории (неизменяемые)» (СТ FNR-22 4.2.2).

Неизменяемая часть постановки истории — дословно в контексте каждого ребёнка,
сразу после его постановки. Список заголовков — настройка story.rules_headings.
"""

from __future__ import annotations

import sqlalchemy as sa
from domain.model.story_rules import (
    DEFAULT_RULES_HEADINGS,
    RULES_MAX_CHARS,
    parse_list_setting,
    rules_text,
)
from repository.models import AppSetting, Task, TaskType
from sqlalchemy.ext.asyncio import AsyncSession

RULES_HEADINGS_KEY = "story.rules_headings"


async def rules_headings(session: AsyncSession) -> tuple[str, ...]:
    value = (
        await session.execute(
            sa.select(AppSetting.value).where(AppSetting.key == RULES_HEADINGS_KEY)
        )
    ).scalar_one_or_none()
    return parse_list_setting(value, DEFAULT_RULES_HEADINGS)


async def story_rules(session: AsyncSession, story: Task) -> str:
    return rules_text(story.description_md or "", await rules_headings(session))


async def story_rules_block(session: AsyncSession, task: Task) -> str | None:
    """Блок для ребёнка истории; у задачи вне истории и у истории без правил — None."""
    if task.story_id is None:
        return None
    story = await session.get(Task, task.story_id)
    if story is None:
        return None
    type_key = (
        await session.execute(sa.select(TaskType.key).where(TaskType.id == story.task_type_id))
    ).scalar_one_or_none()
    if type_key != "story":
        return None
    text = await story_rules(session, story)
    if not text:
        return None
    note = ""
    if len(text) > RULES_MAX_CHARS:
        # история правлена после создания детей: показываем предел и честную пометку
        text = text[:RULES_MAX_CHARS]
        note = (
            f"\n\n⚠ Правила истории длиннее {RULES_MAX_CHARS} знаков — показано начало; "
            "сократить правила должен постановщик истории."
        )
    return (
        f"\n## Правила истории {story.code} (неизменяемые)\n"
        "Дословно из постановки истории. Они обязательны для этой задачи и важнее "
        "пересказа в её постановке; отступление — только из раздела «Разрешённые "
        "отклонения».\n\n" + text + note
    )
