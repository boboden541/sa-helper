"""Файлы-магниты (СТ FNR-22 4.6.3 п.1).

Магнит — файл длиннее порога строк (по маскам файлов), который за окно дней
меняли две и более задачи проекта: в AH-384 общий файл стилей правила почти
каждая задача интерфейса, и он участвовал в большинстве конфликтов. Список
пересчитывается раз в сутки и хранится в настройке merge.magnets.<МНЕМОНИКА>;
он входит в горячие файлы автостарта (4.6.2).

Правки задачи берутся из git: влитая в историю — дифф её merge-коммита,
невлитая — дифф от точки расхождения с родителем, влитая в базу через PR —
дифф merge-коммита базы с именем ветки в сообщении.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import re
from pathlib import Path

import sqlalchemy as sa
from infrastructure.git.worktree import GitError, _git
from repository.models import Project, Task, TaskBranch, TaskType

from daemon.scheduler.helpers import log

KEY_PREFIX = "merge.magnets."
_MAX_FILES = 200


def magnet_key(mnemonic: str) -> str:
    return f"{KEY_PREFIX}{mnemonic.upper()}"


async def magnet_files(session, project_id) -> list[str]:
    """Действующий список магнитов проекта (пересчёт — раз в сутки)."""
    mnemonic = (
        await session.execute(sa.select(Project.mnemonic).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not mnemonic:
        return []
    raw = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": magnet_key(mnemonic)}
        )
    ).scalar_one_or_none()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return []
    files = data.get("files") if isinstance(data, dict) else None
    return [str(f) for f in files] if isinstance(files, list) else []


async def _project_setting(session, key: str, mnemonic: str, cfg: dict, default: str) -> str:
    """Настройка проекта: merge.<x>.<МНЕМОНИКА> перекрывает общий merge.<x>."""
    own = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = :k"),
            {"k": f"{key}.{mnemonic.upper()}"},
        )
    ).scalar_one_or_none()
    return (own if own is not None else cfg.get(key)) or default


def _int(value: str, default: int) -> int:
    try:
        return max(1, int(str(value).strip()))
    except (TypeError, ValueError):
        return default


async def _files(root: Path, old: str, new: str) -> set[str]:
    try:
        out = await _git(["diff", "--name-only", "--no-renames", old, new], cwd=root)
    except GitError:
        return set()
    return {ln.strip() for ln in out.splitlines() if ln.strip()}


async def _rev(root: Path, ref: str) -> str | None:
    try:
        return (
            await _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=root)
        ) or None
    except GitError:
        return None


async def _pr_merge(
    root: Path, base: str, branch: str, since: dt.datetime
) -> tuple[str, str] | None:
    """(первый родитель, merge-коммит) слияния ветки в базу через PR."""
    try:
        out = await _git(
            [
                "log",
                "--first-parent",
                "--merges",
                f"--since={since.isoformat()}",
                "--format=%H%x00%P%x00%s",
                base,
            ],
            cwd=root,
        )
    except GitError:
        return None
    mark = re.compile(rf"(?:^|[\s/]){re.escape(branch)}(?:$|\s)")
    for line in out.splitlines():
        parts = line.split("\x00")
        if len(parts) != 3 or not mark.search(parts[2]):
            continue
        parents = parts[1].split()
        if len(parents) >= 2:
            return parents[0], parts[0]
    return None


async def task_touched_files(
    root: Path, base: str, branch: str, parent: str, merge_commit: str | None, since
) -> set[str]:
    """Файлы, которые изменила работа задачи (см. описание модуля)."""
    if merge_commit and await _rev(root, merge_commit):
        return await _files(root, f"{merge_commit}^1", merge_commit)
    tip = await _rev(root, branch)
    if tip is None:
        return set()
    try:
        mb = await _git(["merge-base", parent, branch], cwd=root)
    except GitError:
        return set()
    if mb.strip() != tip:
        return await _files(root, mb.strip(), tip)
    merged = await _pr_merge(root, base, branch, since)
    return await _files(root, merged[0], merged[1]) if merged else set()


async def _line_count(root: Path, refs: list[str], path: str) -> int:
    for ref in refs:
        try:
            text = await _git(["cat-file", "-p", f"{ref}:{path}"], cwd=root)
        except GitError:
            continue
        return len(text.splitlines())
    return 0


async def compute_magnets(session, project: Project, cfg: dict, now: dt.datetime) -> list[str]:
    from infrastructure.git.branches import base_ref
    from infrastructure.paths import host_to_container

    root = Path(host_to_container(project.path))
    if not (root / ".git").exists():
        return []
    mnem = project.mnemonic
    lines_min = _int(await _project_setting(session, "merge.magnet_lines", mnem, cfg, "600"), 600)
    window = _int(await _project_setting(session, "merge.magnet_window_days", mnem, cfg, "14"), 14)
    min_tasks = _int(await _project_setting(session, "merge.magnet_min_tasks", mnem, cfg, "2"), 2)
    globs_raw = await _project_setting(session, "merge.magnet_globs", mnem, cfg, "*.css,*.tsx")
    globs = [g.strip() for g in globs_raw.replace("\n", ",").split(",") if g.strip()]
    since = now - dt.timedelta(days=window)
    base = await base_ref(root, project.base_branch or "main")

    rows = (
        await session.execute(
            sa.select(Task.code, Task.story_id, TaskBranch.branch_name, TaskBranch.merge_commit)
            .join(TaskBranch, TaskBranch.task_id == Task.id)
            .join(TaskType, TaskType.id == Task.task_type_id)
            .where(
                Task.project_id == project.id,
                TaskType.key != "story",
                Task.repo_path.is_(None),
                sa.or_(Task.updated_at >= since, TaskBranch.merged_at >= since),
            )
        )
    ).all()
    story_branches = dict(
        (
            await session.execute(
                sa.select(TaskBranch.task_id, TaskBranch.branch_name)
                .join(Task, Task.id == TaskBranch.task_id)
                .join(TaskType, TaskType.id == Task.task_type_id)
                .where(Task.project_id == project.id, TaskType.key == "story")
            )
        ).all()
    )
    touched_by: dict[str, set[str]] = {}
    seen_refs: list[str] = [base]
    for code, story_id, branch, merge_commit in rows:
        parent = story_branches.get(story_id) or base
        files = await task_touched_files(root, base, branch, parent, merge_commit, since)
        for f in files:
            touched_by.setdefault(f, set()).add(code)
        if branch not in seen_refs:
            seen_refs.append(branch)
    out: list[str] = []
    for path, codes in sorted(touched_by.items()):
        if len(codes) < min_tasks:
            continue
        name = path.rsplit("/", 1)[-1]
        if not any(fnmatch.fnmatchcase(path, g) or fnmatch.fnmatchcase(name, g) for g in globs):
            continue
        if await _line_count(root, seen_refs, path) > lines_min:
            out.append(path)
    return out[:_MAX_FILES]


async def tick_magnets(session, cfg: dict, now: dt.datetime | None = None) -> int:
    """Раз в сутки на проект: пересчёт списка магнитов. Возвращает число
    пересчитанных проектов (0 — сегодня уже считали)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date().isoformat()
    projects = (
        (
            await session.execute(
                sa.select(Project).where(Project.is_archived.is_(False), Project.path.is_not(None))
            )
        )
        .scalars()
        .all()
    )
    done = 0
    for project in projects:
        key = magnet_key(project.mnemonic)
        raw = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": key}
            )
        ).scalar_one_or_none()
        try:
            if raw and json.loads(raw).get("at") == today:
                continue
        except (ValueError, AttributeError):
            pass
        try:
            files = await compute_magnets(session, project, cfg, now)
        except (GitError, OSError):
            log.info("магниты %s не пересчитаны", project.mnemonic, exc_info=True)
            files = []
        await session.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES (:k, :v) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"k": key, "v": json.dumps({"at": today, "files": files}, ensure_ascii=False)},
        )
        done += 1
    if done:
        await session.commit()
    return done
