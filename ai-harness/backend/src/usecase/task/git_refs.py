"""Ветки задачи по релизной политике 24.12.2026: своя ветка и родитель.

- история: своя ветка story/<код>-<slug>, родитель — базовая ветка проекта;
- задача истории (common_task/bug с story_id): task/<код>, родитель — ветка
  истории, в неё же демон вливает задачу перед done;
- одиночная задача: task/<код>, родитель — базовая ветка; не вливается
  никуда — PR в базовую делает человек.

Имя ветки истории фиксируется строкой task_branch при создании — правка
заголовка истории ветку не переименовывает.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from infrastructure.git.branches import base_ref, story_branch_name, task_branch_name
from infrastructure.paths import host_to_container, task_repo_root
from repository.models import Project, Task, TaskBranch, TaskType
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class BranchNames:
    branch: str
    story_code: str | None
    story_branch: str | None


@dataclass(frozen=True)
class TaskGitRefs:
    root: str  # корень репозитория задачи в координатах контейнера
    branch: str  # своя ветка
    parent: str  # догон и слияние: ветка истории или базовая ссылка
    base: str  # базовая ссылка проекта (origin/<base> или локальная)
    story_code: str | None
    story_branch: str | None


async def _type_key(session: AsyncSession, task: Task) -> str | None:
    return (
        await session.execute(sa.select(TaskType.key).where(TaskType.id == task.task_type_id))
    ).scalar_one_or_none()


async def stored_branch(session: AsyncSession, task_id) -> str | None:
    query = sa.select(TaskBranch.branch_name).where(TaskBranch.task_id == task_id)
    return (await session.execute(query)).scalar_one_or_none()


async def branch_names(session: AsyncSession, task: Task) -> BranchNames:
    """Имена веток без обращения к git (карточка, контекст агента)."""
    own = await stored_branch(session, task.id)
    if await _type_key(session, task) == "story":
        return BranchNames(own or story_branch_name(task.code, task.title), None, None)
    story = await session.get(Task, task.story_id) if task.story_id else None
    if story is not None and await _type_key(session, story) == "story":
        sb = await stored_branch(session, story.id) or story_branch_name(story.code, story.title)
        return BranchNames(own or task_branch_name(task.code), story.code, sb)
    return BranchNames(own or task_branch_name(task.code), None, None)


async def task_git_refs(
    session: AsyncSession, task: Task, *, fetch: bool = False
) -> TaskGitRefs | None:
    """Ветки задачи + базовая ссылка из git. Нет пути проекта или репозитория — None."""
    project = await session.get(Project, task.project_id)
    if project is None or not project.path:
        return None
    root = host_to_container(task_repo_root(project.path, task.repo_path))
    if not (Path(root) / ".git").exists():
        return None
    base = await base_ref(Path(root), project.base_branch or "main", fetch=fetch)
    names = await branch_names(session, task)
    return TaskGitRefs(
        root=root,
        branch=names.branch,
        parent=names.story_branch or base,
        base=base,
        story_code=names.story_code,
        story_branch=names.story_branch,
    )
