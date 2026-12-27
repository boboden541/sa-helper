"""Охват файлов в контексте агента (СТ FNR-22 4.6.2, 4.6.4, 4.6.5).

- исполнителю — объявленный охват задачи;
- ревьюеру и тестировщику — изменённые файлы вне охвата и файлы, где правка
  только форматирует (пустой дифф без учёта пробелов и пустых строк);
- исполнителю и ревьюеру — предупреждение, если задача вне истории задевает зону
  активной истории (поле охвата у истории). Это не гейт.
"""

from __future__ import annotations

import sqlalchemy as sa
from domain.model.story_rules import path_matches
from infrastructure.git.worktree import GitError, _git
from repository.models import Task, TaskType
from sqlalchemy.ext.asyncio import AsyncSession

# история с зоной считается активной, пока не закрыта и не ждёт в очереди
_INACTIVE_STORY = ("pending", "done", "canceled", "completed")
_LIST_CAP = 30


async def _branch_delta(session: AsyncSession, task: Task) -> tuple[list[str], list[str]] | None:
    """(изменённые файлы ветки задачи от точки ответвления, только форматирование).
    Нет репозитория или ветки — None."""
    from usecase.task.git_refs import task_git_refs

    try:
        refs = await task_git_refs(session, task)
    except Exception:  # noqa: BLE001 — нет git: блок не строится
        return None
    if refs is None:
        return None
    head = f"refs/heads/{refs.branch}"
    try:
        base = (await _git(["merge-base", refs.parent, head], cwd=refs.root)).strip()
        names = await _git(["diff", "--name-only", "--no-renames", base, head], cwd=refs.root)
        meaning = await _git(
            ["diff", "-w", "--ignore-blank-lines", "--numstat", "--no-renames", base, head],
            cwd=refs.root,
        )
    except GitError:
        return None
    changed = [n.strip() for n in names.splitlines() if n.strip()]
    meaningful = {line.split("\t", 2)[2] for line in meaning.splitlines() if line.count("\t") >= 2}
    format_only = [f for f in changed if f not in meaningful]
    return changed, format_only


async def branch_changed_files(session: AsyncSession, task: Task) -> list[str] | None:
    delta = await _branch_delta(session, task)
    return delta[0] if delta else None


async def zone_hits(
    session: AsyncSession, task: Task, changed: list[str]
) -> list[tuple[str, list[str]]]:
    """Активные истории проекта (кроме своей), чью зону задевают изменения задачи."""
    if not changed:
        return []
    stories = (
        await session.execute(
            sa.select(Task.code, Task.file_scope)
            .join(TaskType, TaskType.id == Task.task_type_id)
            .where(
                TaskType.key == "story",
                Task.project_id == task.project_id,
                Task.file_scope.is_not(None),
                Task.status_key.notin_(_INACTIVE_STORY),
                Task.id != task.id,
                *([Task.id != task.story_id] if task.story_id else []),
            )
            .order_by(Task.code)
        )
    ).all()
    hits: list[tuple[str, list[str]]] = []
    for code, zone in stories:
        paths = [f for f in changed if path_matches(f, zone or [])]
        if paths:
            hits.append((code, paths))
    return hits


def zone_line(code: str, paths: list[str]) -> str:
    shown = ", ".join(paths[:5]) + (f" и ещё {len(paths) - 5}" if len(paths) > 5 else "")
    return f"задевает зону истории {code} ({shown})"


def _listing(paths: list[str]) -> str:
    lines = [f"- {p}" for p in paths[:_LIST_CAP]]
    if len(paths) > _LIST_CAP:
        lines.append(f"- … и ещё {len(paths) - _LIST_CAP}")
    return "\n".join(lines)


async def scope_block(session: AsyncSession, task: Task, type_key: str) -> str | None:
    """Секция «Охват файлов» для контекста; None — показать нечего. У истории
    охват — её зона: перечни правок строятся только у задач."""
    if type_key == "story":
        return None
    from domain.flow.behaviors import status_def

    try:
        stage_kind = getattr(await status_def(session, task), "kind", None)
    except Exception:  # noqa: BLE001 — статуса нет в графе: перечни ревью не строятся
        stage_kind = None
    parts: list[str] = []
    scope = list(task.file_scope or [])
    if scope:
        parts.append(
            "Объявленный охват (что задача меняет): " + ", ".join(f"`{p}`" for p in scope[:20])
        )
    delta = await _branch_delta(session, task)
    if delta is not None:
        changed, format_only = delta
        if stage_kind in ("review", "acceptance"):
            if scope:
                outside = [f for f in changed if not path_matches(f, scope)]
                if outside:
                    parts.append(
                        "Изменено ВНЕ охвата — прими с обоснованием в отчёте или верни задачу:\n"
                        + _listing(outside)
                    )
            if format_only:
                parts.append(
                    "Правки ТОЛЬКО форматирования (дифф пуст без учёта пробелов) — лишний "
                    "участок для конфликта с соседями, находка «существенно»:\n"
                    + _listing(format_only)
                )
        hits = await zone_hits(session, task, changed)
        if hits:
            parts.append(
                "⚠ Зона другой истории (предупреждение, не запрет): правку переносят в ветку "
                "истории её задачей или делают минимальной и отмечают в отчёте:\n"
                + "\n".join(f"- {zone_line(code, paths)}" for code, paths in hits)
            )
    if not parts:
        return None
    return "\n## Охват файлов (FNR-22)\n" + "\n".join(parts)
