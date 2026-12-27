"""Охват файлов и «горячие» файлы в автостарте (СТ FNR-22 4.6.2).

Задача истории не стартует из очереди (AUTO_START), пока работает соседка той же
истории, чей охват пересекается с её охватом по горячему файлу: демон ставит
связь «после» (do_after) и пишет в хронику «ждёт <код>: общий горячий файл
<путь>». В AH-384 параллельные задачи правили общий файл стилей, App.tsx и
клиент API — конфликты вскрывались при вливании, когда работа уже сделана.

Горячие файлы — настройка merge.hot_files (глобально) и merge.hot_files.<МНЕМОНИКА>
(проект), плюс файлы-магниты (4.6.3).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import sqlalchemy as sa
from domain.model.story_rules import parse_list_setting, path_matches
from repository.models import AppSetting, Chronicle, FlowStatus, Project, Task, TaskRelation

from daemon.scheduler.helpers import _chronicle

HOT_FILES_KEY = "merge.hot_files"
NO_SCOPE_NOTE = "Охват файлов не объявлен"
# очередь до старта и закрытые/стоящие — не «работающая соседка»
_NOT_RUNNING = ("pending", "todo", "blocked", "done", "canceled")
_GLOB_CHARS = set("*?[")


async def hot_file_patterns(session, project_id) -> list[str]:
    """Горячие файлы проекта: глобальная настройка + проектная."""
    project = await session.get(Project, project_id)
    keys = [HOT_FILES_KEY]
    if project is not None:
        keys.append(f"{HOT_FILES_KEY}.{project.mnemonic}")
    rows = (
        await session.execute(
            sa.select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(keys))
        )
    ).all()
    patterns: list[str] = []
    for _key, value in sorted(rows):
        for p in parse_list_setting(value):
            if p not in patterns:
                patterns.append(p)
    # файлы-магниты проекта (Т18, СТ 4.6.3) дополняют горячие файлы
    from daemon.scheduler.magnets import magnet_files

    for p in await magnet_files(session, project_id):
        if p not in patterns:
            patterns.append(p)
    return patterns


async def _tree_files(root: str, ref: str | None) -> list[str]:
    """Файлы ветки (ls-tree) — горячие шаблоны раскрываются по реальным путям."""
    args = ["git", "-c", "core.quotepath=false", "-C", root]
    args += ["ls-tree", "-r", "--name-only", ref] if ref else ["ls-files"]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
    except (OSError, asyncio.TimeoutError):
        return []
    if proc.returncode != 0:
        return []
    return [line for line in out.decode("utf-8", "replace").splitlines() if line.strip()]


def hot_overlap(scope_a, scope_b, hot: list[str], files: list[str]) -> list[str]:
    """Горячие файлы, которые входят в оба охвата."""
    shared = [
        f
        for f in files
        if path_matches(f, hot) and path_matches(f, scope_a) and path_matches(f, scope_b)
    ]
    for h in hot:  # точный путь ещё не созданного файла
        if not (_GLOB_CHARS & set(h)) and h not in shared and h not in files:
            if path_matches(h, scope_a) and path_matches(h, scope_b):
                shared.append(h)
    return shared


async def _note_once(session, task_id, prefix: str, message: str) -> None:
    seen = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(Chronicle)
            .where(Chronicle.task_id == task_id, Chronicle.message.startswith(prefix))
        )
    ).scalar_one()
    if not seen:
        session.add(_chronicle(task_id, "auto", message))


async def _files_for(session, task) -> list[str]:
    from usecase.task.git_refs import task_git_refs

    try:
        refs = await task_git_refs(session, task)
    except Exception:  # noqa: BLE001 — нет git: сравниваем только точные пути
        return []
    if refs is None:
        return []
    ref = refs.story_branch if refs.story_branch else None
    files = await _tree_files(refs.root, ref) if Path(refs.root).exists() else []
    if not files and ref:
        files = await _tree_files(refs.root, None)  # ветки истории ещё нет
    return files


async def hot_file_wait(session, task) -> str | None:
    """Причина ожидания или None. Ставит do_after и пишет хронику один раз на
    пару задач; у задачи без охвата — одно предупреждение «охват не объявлен»."""
    if task.story_id is None:
        return None
    if not task.file_scope:
        await _note_once(
            session,
            task.id,
            NO_SCOPE_NOTE,
            f"{NO_SCOPE_NOTE}: автостарт не проверяет общие горячие файлы с соседями "
            "(СТ FNR-22 4.6.2) — охват задаёт планировщик или человек на карточке",
        )
        return None
    hot = await hot_file_patterns(session, task.project_id)
    if not hot:
        return None
    running = (
        await session.execute(
            sa.select(Task)
            .outerjoin(
                FlowStatus,
                sa.and_(
                    FlowStatus.flow_version_id == Task.flow_version_id,
                    FlowStatus.status_key == Task.status_key,
                ),
            )
            .where(
                Task.story_id == task.story_id,
                Task.id != task.id,
                Task.status_key.notin_(_NOT_RUNNING),
                # схемы со своими статусами: закрытые и стоящие — не «работающие»
                sa.func.coalesce(FlowStatus.is_terminal, False).is_(False),
                sa.func.coalesce(FlowStatus.is_blocking, False).is_(False),
                Task.file_scope.is_not(None),
            )
        )
    ).scalars()
    running = list(running)
    if not running:
        return None
    files = await _files_for(session, task)
    for other in sorted(running, key=lambda t: t.code):
        shared = hot_overlap(task.file_scope, other.file_scope or [], hot, files)
        if not shared:
            continue
        exists = (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRelation)
                .where(
                    TaskRelation.from_task == task.id,
                    TaskRelation.to_task == other.id,
                    TaskRelation.kind == "do_after",
                )
            )
        ).scalar_one()
        reason = f"ждёт {other.code}: общий горячий файл {shared[0]}"
        if len(shared) > 1:
            reason += f" (и ещё {len(shared) - 1})"
        if not exists:
            session.add(TaskRelation(from_task=task.id, to_task=other.id, kind="do_after"))
            session.add(_chronicle(task.id, "auto", reason[:1].upper() + reason[1:]))
        return reason
    return None


async def note_zone_hits(session, task) -> int:
    """Т19 (СТ 4.6.4): правка задачи вне истории задевает зону активной истории —
    запись в хронику задачи, одна на историю. Предупреждение, не гейт."""
    from usecase.task.scope_bundle import branch_changed_files, zone_hits, zone_line

    changed = await branch_changed_files(session, task)
    if not changed:
        return 0
    noted = 0
    for code, paths in await zone_hits(session, task, changed):
        line = zone_line(code, paths)
        prefix = line[:1].upper() + line[1:].split(" (", 1)[0]
        await _note_once(session, task.id, prefix, prefix + line[len(prefix) :])
        noted += 1
    return noted
