"""Догон базы в ветку истории (СТ FNR-22 4.6.1, 4.6.7).

Раньше конфликт догона базы в ветку истории откладывался «до этапа ПСИ
истории»: дети дальше переписывали те же файлы, и свести изменения к ПСИ
становилось намного труднее (AH-384, 27.12.2026). Теперь конфликт сразу
становится дочерней задачей истории «Догон <база> → история: конфликт»:
постановку собирает демон, ещё не стартовавшие дети ждут её, база вливается
в ветку задачи догона, разрешение конфликта получает агент существующим
блоком конфликт-файлов. Задачу создаёт демон напрямую — валидации создания
детей агентом к ней не применяются.
"""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from infrastructure.git.protected_paths import DEFAULT_PROTECTED, is_protected
from infrastructure.git.worktree import GitError, MergeConflict, _git
from repository.models import Tag, Task, TaskRelation, TaskTag, User
from usecase.task.blockers import SYNC_TAG

from daemon.scheduler.helpers import _chronicle, log

RULE = "BASE_SYNC"
# «На рассмотрении», «Бэклог», «К работе» — дети, которые ещё не начали работу
NOT_STARTED = ("pending", "backlog", "todo")
CLOSED = ("done", "canceled")
_UI_SUFFIXES = (".tsx", ".ts", ".jsx", ".js", ".css", ".scss", ".less", ".vue", ".html")
_FILES_MARK = "\n## Конфликтные файлы\n"
_LOG_LIMIT = 8


class MarkerFile(str):
    """Файл, закоммиченный демоном с маркерами конфликта при вливании базы в
    ветку задачи догона: агент сводит стороны в файле и делает обычный коммит."""


class ConflictMarkersLeft(MergeConflict):
    """Ветка задачи догона несёт несведённые маркеры конфликта — вливание в
    историю остановлено; note — текст для задачи (merge_stop_note)."""

    def __init__(self, files: list[str]) -> None:
        listing = "\n".join(f"- {f}" for f in files[:30])
        self.note = (
            f"Вливание остановлено: в ветке задачи догона остались маркеры конфликта "
            f"({len(files)}).\nФайлы:\n{listing}\nРазработчику: сведи обе стороны в этих "
            "файлах, удали строки `<<<<<<<`, `|||||||`, `=======`, `>>>>>>>`, закоммить."
        )
        super().__init__(self.note.split("\n", 1)[0], files)


def sync_conflict_section(parent_branch: str, files: list[str]) -> str:
    """Блок контекста о конфликте догона перед прогоном (run.py)."""
    shown = ", ".join(files) or "(список недоступен)"
    if files and all(isinstance(f, MarkerFile) for f in files):
        return (
            "\n\n## Догон базы — конфликтные места закоммичены с маркерами (важно)\n"
            "Демон сам влил базу в ветку задачи догона (защищённые файлы `.claude/**` "
            "взяты из базы). Несведённые места оставлены маркерами diff3 "
            "(`<<<<<<<` сторона истории, `|||||||` общий предок, `=======`, `>>>>>>>` "
            f"сторона базы) в файлах: {shown}.\n"
            "Сведи ОБЕ стороны по смыслу прямо в файлах, удали маркеры, `git add` и обычный "
            "`git commit`. `git merge` не нужен — слияние уже закоммичено."
        )
    return (
        "\n\n## Синхронизация ветки с родительской — конфликт (важно)\n"
        f"Перед прогоном демон не смог слить «{parent_branch}» в ветку задачи — конфликт "
        f"в файлах: {shown}.\n"
        "Разреши конфликт сам и продолжай работу этапа на объединённом коде "
        "(незакоммиченные правки этих файлов — сначала коммит): "
        f"`git merge {parent_branch}`, устрани маркеры `<<<<<<<` "
        "(ЧУЖИЕ секции не выбрасывай — объединяй обе стороны), `git add`, "
        "`git commit` с осмысленным сообщением."
    )


def sync_conflict_resume(base_branch: str, files: list[str]) -> str:
    """То же для дельта-промта продолжения сессии (resume.py)."""
    shown = ", ".join(files[:10])
    if files and all(isinstance(f, MarkerFile) for f in files):
        return (
            f"## Догон базы: маркеры конфликта закоммичены\nФайлы: {shown}. Сведи обе "
            "стороны в файлах, удали маркеры и закоммить (`git merge` не нужен)."
        )
    return (
        f"## Конфликт догона `{base_branch}`\nФайлы: {shown}. "
        f"Выполни `git merge {base_branch}`, объедини ОБЕ стороны, удали `<<<<<<<` и закоммить."
    )


def rerere_note(files: list[str]) -> str:
    shown = ", ".join(files[:8]) + (f" (и ещё {len(files) - 8})" if len(files) > 8 else "")
    return (
        f"Применено запомненное решение конфликта: {shown} — тесты и проверки "
        "прогоняются, как после ручного решения"
    )


def sync_task_title(base: str) -> str:
    return f"Догон {base} → история: конфликт"[:64]


def file_tags(files: list[str]) -> list[str]:
    tags = [SYNC_TAG]
    if any("frontend/" in f or f.endswith(_UI_SUFFIXES) for f in files):
        tags.append("ui")
    backend = ("backend/", "daemon/")
    if any(f.endswith(".py") or f.startswith(backend) or "/backend/" in f for f in files):
        tags.append("backend")
    return tags


async def _merge_tree_conflicts(root, base: str, story_branch: str) -> list[str]:
    """Полный перечень конфликтных файлов слияния базы в историю (догон
    отдаёт только первые 10); код 1 merge-tree — есть конфликты."""
    import asyncio

    proc = await asyncio.create_subprocess_exec(
        "git",
        "-c",
        "core.quotepath=false",
        "merge-tree",
        "--write-tree",
        "--name-only",
        "--no-messages",
        story_branch,
        base,
        cwd=str(root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, _err = await asyncio.wait_for(proc.communicate(), timeout=120)
    if proc.returncode != 1:
        return []
    lines = [ln.strip() for ln in out.decode(errors="replace").splitlines()[1:] if ln.strip()]
    return list(dict.fromkeys(lines))


async def _side_log(root, merge_base: str, ref: str, path: str) -> list[str]:
    try:
        out = await _git(
            ["log", f"-n{_LOG_LIMIT}", "--format=%h %s", f"{merge_base}..{ref}", "--", path],
            cwd=root,
        )
    except GitError:
        return []
    return [ln for ln in out.splitlines() if ln.strip()]


async def _name_status(root, old: str, new: str) -> dict[str, str]:
    try:
        out = await _git(["diff", "--name-status", "--no-renames", old, new], cwd=root)
    except GitError:
        return {}
    result: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 2:
            result[parts[1]] = parts[0][:1]
    return result


async def delete_modify(root, merge_base: str, base: str, story_branch: str) -> list[str]:
    """Строки «путь — удалён в X, изменён в Y» для файлов, которые одна сторона
    удалила, а другая изменила."""
    side_base = await _name_status(root, merge_base, base)
    side_story = await _name_status(root, merge_base, story_branch)
    rows: list[str] = []
    for path in sorted(set(side_base) & set(side_story)):
        a, b = side_base[path], side_story[path]
        if a == "D" and b == "M":
            rows.append(f"{path} — удалён в базе, изменён в истории")
        elif a == "M" and b == "D":
            rows.append(f"{path} — удалён в истории, изменён в базе")
    return rows


async def build_sync_section(root, base: str, story_branch: str, files: list[str]) -> str:
    """Раздел постановки: файлы, намерение каждой стороны (коммиты с сообщениями),
    удалённые с одной стороны и изменённые с другой — по правилу Т21."""
    try:
        merge_base = await _git(["merge-base", base, story_branch], cwd=root)
    except GitError:
        merge_base = ""
    lines = [_FILES_MARK.strip("\n")]
    lines += [f"- `{f}`" for f in files]
    if merge_base:
        for f in files:
            lines.append(f"\n### {f}")
            lines.append(f"Коммиты базы ({base}):")
            lines += [f"- {c}" for c in await _side_log(root, merge_base, base, f)] or ["- —"]
            lines.append(f"Коммиты истории ({story_branch}):")
            lines += [f"- {c}" for c in await _side_log(root, merge_base, story_branch, f)] or [
                "- —"
            ]
        dm = await delete_modify(root, merge_base, base, story_branch)
        if dm:
            lines.append("\n## Удалён с одной стороны, изменён с другой")
            for row in dm:
                path = row.split(" — ", 1)[0]
                rule = (
                    " → защищённый файл: вернуть из базы, удалять нельзя (Т21)"
                    if is_protected(path, DEFAULT_PROTECTED)
                    else " → решить по смыслу: удаление оставить, только если правка другой "
                    "стороны не нужна"
                )
                lines.append(f"- {row}{rule}")
    return "\n".join(lines)


def sync_description(base: str, story_branch: str, section: str) -> str:
    return (
        f"Демон не смог влить «{base}» в ветку истории `{story_branch}`: конфликт "
        "слияния (СТ FNR-22 4.6.1). Постановку собрал демон.\n\n"
        "## Что сделать\n"
        f"1. Демон сам вливает «{base}» в ветку этой задачи (ответвлена от ветки истории) "
        "перед прогоном: защищённые файлы `.claude/**` берутся из базы, остальные "
        "конфликтные места закоммичены с маркерами diff3 (`<<<<<<<` история, `|||||||` "
        "общий предок, `>>>>>>>` база). `git merge` руками не нужен.\n"
        "2. Своди по смыслу ОБЕ стороны: сохрани намерение базы и намерение истории "
        "(см. коммиты по каждому файлу ниже). Не принимай одну сторону целиком "
        "(`--ours`/`--theirs` для файла — нарушение).\n"
        "3. Защищённые файлы (`.claude/**`, настройка merge.protected_paths) не удалять: "
        "удалённый в истории и изменённый в базе файл правил агентов возвращается из базы.\n"
        "4. Перед переходом: тесты проекта зелёные, маркеров `<<<<<<<` нет, защищённые "
        "файлы на месте; вливание в историю проходит защиту сданной работы соседей.\n"
        "5. Если запомненное решение конфликта (rerere) неверно — `git rerere forget <путь>` "
        "и реши заново.\n\n"
        "Ещё не стартовавшие задачи истории ждут эту задачу (связь «заблокирована до»).\n" + section
    )


async def open_sync_task(session, story_id) -> Task | None:
    return (
        await session.execute(
            sa.select(Task)
            .join(TaskTag, TaskTag.task_id == Task.id)
            .join(Tag, Tag.id == TaskTag.tag_id)
            .where(
                Task.story_id == story_id,
                Tag.label == SYNC_TAG,
                Task.status_key.notin_(CLOSED),
            )
            .order_by(Task.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()


async def is_sync_task(session, task) -> bool:
    if task.story_id is None:
        return False
    row = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(TaskTag)
            .join(Tag, Tag.id == TaskTag.tag_id)
            .where(TaskTag.task_id == task.id, Tag.label == SYNC_TAG)
        )
    ).scalar_one()
    return bool(row)


async def _daemon_actor(session, task) -> User | None:
    """Автор задачи догона — агент, назначенный на текущий статус задачи
    прогона (как у отчётов этапа); запасной — любой агент."""
    from repository.models import Assignment

    agent = (
        await session.execute(
            sa.select(User)
            .join(Assignment, Assignment.user_id == User.id)
            .where(
                Assignment.task_type_id == task.task_type_id,
                Assignment.status_key == task.status_key,
                User.user_type == "agent",
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if agent is not None:
        return agent
    return (
        await session.execute(
            sa.select(User).where(User.user_type == "agent").order_by(User.created_at).limit(1)
        )
    ).scalar_one_or_none()


async def block_unstarted_children(session, story_id, sync_task_id) -> list[str]:
    """Нестартовавшие дети истории ждут задачу догона; работающие — нет."""
    children = (
        await session.execute(
            sa.select(Task).where(
                Task.story_id == story_id,
                Task.id != sync_task_id,
                Task.status_key.in_(NOT_STARTED),
            )
        )
    ).scalars()
    linked: list[str] = []
    for child in children:
        exists = (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRelation)
                .where(
                    TaskRelation.from_task == child.id,
                    TaskRelation.to_task == sync_task_id,
                    TaskRelation.kind == "blocked_by",
                )
            )
        ).scalar_one()
        if not exists:
            session.add(TaskRelation(from_task=child.id, to_task=sync_task_id, kind="blocked_by"))
            linked.append(child.code)
    return linked


async def ensure_sync_task(
    session, story: Task, running: Task, root, base: str, story_branch: str, files: list[str]
) -> tuple[str | None, bool]:
    """(код задачи догона, заведена ли сейчас). Открытая задача догона у
    истории одна: повторный конфликт с новыми файлами дописывается в неё."""
    from usecase.story.reference import bump_reference, desc_hash
    from usecase.task.create_task import CreateTaskInput, create_task

    files = files or ["(перечень недоступен)"]
    existing = await open_sync_task(session, story.id)
    if existing is not None:
        known = existing.description_md.split(_FILES_MARK, 1)[-1]
        fresh = [f for f in files if f"`{f}`" not in known]
        if fresh:
            section = await build_sync_section(root, base, story_branch, fresh)
            existing.description_md += "\n\n## Повторный конфликт догона\n" + section
            existing.ref_hash = desc_hash(existing.description_md)
            await bump_reference(session, existing, "повторный конфликт догона базы")
            scope = list(existing.file_scope or [])
            existing.file_scope = scope + [f for f in fresh if f not in scope]
            session.add(
                _chronicle(
                    story.id,
                    RULE,
                    f"Повторный конфликт догона «{base}»: в задачу {existing.code} дописаны "
                    f"файлы {', '.join(fresh[:5])}",
                )
            )
        await block_unstarted_children(session, story.id, existing.id)
        await session.flush()
        return existing.code, False

    actor = await _daemon_actor(session, running)
    if actor is None:
        log.warning("задача догона %s не заведена: нет пользователя-агента", story.code)
        return None, False
    from repository.models import Project

    project = await session.get(Project, story.project_id)
    section = await build_sync_section(root, base, story_branch, files)
    created = await create_task(
        session,
        actor,
        CreateTaskInput(
            project_mnemonic=project.mnemonic,
            type_key="common_task",
            title=sync_task_title(base),
            priority="high",
            author_tag="by_ai",
            tags=file_tags(files),
            description_md=sync_description(base, story_branch, section),
            story_code=story.code,
            repo_path=running.repo_path,
        ),
    )
    task = await session.get(Task, created.id)
    task.file_scope = [f for f in files if not f.startswith("(")]
    linked = await block_unstarted_children(session, story.id, created.id)
    if linked:
        session.add(
            _chronicle(
                story.id,
                RULE,
                f"Задачи {', '.join(linked)} ждут задачу догона {created.code} "
                "(связь «заблокирована до»)",
            )
        )
    await session.flush()
    return created.code, True


async def _ensure_in_side_session(session, story_id, task_id, root, base, story_branch, files):
    from sqlalchemy.ext.asyncio import AsyncSession

    if session.bind is None:  # без движка — в той же сессии (тесты-заглушки)
        story = await session.get(Task, story_id)
        running = await session.get(Task, task_id)
        return await ensure_sync_task(session, story, running, root, base, story_branch, files)
    async with AsyncSession(session.bind, expire_on_commit=False) as side:
        story = await side.get(Task, story_id)
        running = await side.get(Task, task_id)
        result = await ensure_sync_task(side, story, running, root, base, story_branch, files)
        await side.commit()
        return result


async def on_story_sync(session, task, refs, st: dict) -> None:
    """Итог догона базы в ветку истории перед прогоном ребёнка истории."""
    from usecase.journal.notifications import raise_event

    if st.get("synced"):
        session.add(
            _chronicle(
                task.story_id,
                "auto",
                f"Ветка истории догнала «{refs.base}» (auto-sync, {str(st.get('commit'))[:10]})",
            )
        )
        if st.get("rerere"):
            session.add(_chronicle(task.story_id, RULE, rerere_note(st["rerere"])))
        return
    reason = st.get("reason")
    if reason == "conflict":
        # id — до коммита: сбой заведения не должен трогать объекты подготовки
        task_id, story_id = task.id, task.story_id
        story = await session.get(Task, story_id)
        story_code = story.code
        root = refs.root
        files = await _merge_tree_conflicts(root, refs.base, refs.story_branch)
        files = files or list(st.get("files") or [])
        # заведение — в отдельной сессии (create_task коммитит): сбой откатывает
        # только его, объекты подготовки прогона не истекают
        await session.commit()
        try:
            code, created = await _ensure_in_side_session(
                session, story_id, task_id, root, refs.base, refs.story_branch, files
            )
        except Exception:  # noqa: BLE001 — сбой заведения не роняет подготовку прогона
            log.warning("задача догона %s не заведена", story_code, exc_info=True)
            code, created = None, False
        note = (
            f"Догон «{refs.base}» не выполнен: конфликт, заведена задача {code}"
            if created
            else f"Догон «{refs.base}» не выполнен: конфликт, разрешает задача {code}"
            if code
            else f"Догон «{refs.base}» не выполнен: конфликт — задачу догона завести не удалось"
        )
        note += f" ({', '.join(files[:5]) or 'файлы недоступны'})"
        session.add(_chronicle(task_id, RULE, note))
        if created:
            session.add(_chronicle(story_id, RULE, note))
    elif reason == "dirty":
        files = ", ".join((st.get("files") or [])[:5]) or "файлы недоступны"
        session.add(
            _chronicle(
                task.id,
                "auto",
                f"Догон «{refs.base}» в ветку истории {refs.story_branch} не выполнен "
                f"(незакоммиченные изменения рабочей копии истории: {files}) — "
                "задача работает на текущей ветке истории",
            )
        )
        story = await session.get(Task, task.story_id)
        await raise_event(
            session,
            story.code,
            "story_worktree_dirty",
            f"История {story.code}: нужна уборка рабочей копии истории — догон «{refs.base}» "
            f"не выполнен из-за незакоммиченных изменений ({files})",
            str(st.get("stderr") or "")[:500],
        )


async def merge_base_into_sync_task(session, task, refs, proj) -> tuple[str, list[str]] | None:
    """Задача догона: перед прогоном демон сам вливает базу в её ветку
    (infrastructure/git/base_merge.py — со снятой ссылкой .claude, защищённые
    пути из базы, остальные конфликты — коммитом с маркерами). Пока маркеры не
    сведены — (ветка истории, файлы-MarkerFile) для блока контекста; None —
    не задача догона или сводить нечего."""
    from infrastructure.git.base_merge import marker_files, merge_base_keeping_protected
    from infrastructure.git.protected_paths import SETTING_KEY, parse_patterns
    from infrastructure.git.worktree import worktree_code, worktree_path_for

    if not await is_sync_task(session, task):
        return None
    raw = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": SETTING_KEY}
        )
    ).scalar_one_or_none()
    root = Path(refs.root)
    res = await merge_base_keeping_protected(
        root, task.code, refs.branch, refs.base, parse_patterns(raw)
    )
    state = res.get("state")
    if state in ("merged", "markers"):
        extra = ""
        if res.get("protected"):
            extra += f"; защищённые файлы взяты из базы: {', '.join(res['protected'][:5])}"
        if res.get("files"):
            extra += f"; маркеры конфликта для разрешения: {', '.join(res['files'][:5])}"
        if res.get("rerere"):
            extra += f"; {rerere_note(res['rerere'])}"
        session.add(
            _chronicle(
                task.id,
                RULE,
                f"База «{refs.base}» влита демоном в ветку задачи догона "
                f"({str(res.get('commit'))[:10]}){extra}",
            )
        )
    elif state in ("dirty", "error"):
        session.add(
            _chronicle(
                task.id,
                RULE,
                f"Вливание «{refs.base}» в ветку задачи догона не выполнено ({state}): "
                + (
                    "незакоммиченные правки копии пересекаются с базой — закоммить работу, "
                    "демон повторит перед следующим прогоном"
                    if state == "dirty"
                    else f"не удалось разрешить {', '.join(res.get('files') or [])[:200]}"
                ),
            )
        )
    left = await marker_files(worktree_path_for(str(root), worktree_code(task.code)), refs.parent)
    if left:
        return refs.parent, [MarkerFile(f) for f in left]
    return None


async def sync_merge_guard(session, task, refs, guard):
    """Вливание задачи догона в историю (СТ FNR-22 4.6.1 п.4, 4.6.6): несведённые
    маркеры — стоп; удаление защищённого файла, которого нет и в базе, — не
    нарушение (задуманное удаление пришло из базы)."""
    import dataclasses

    from infrastructure.git.base_merge import marker_files

    if not await is_sync_task(session, task):
        return guard
    left = await marker_files(Path(refs.root), refs.story_branch, ref=refs.branch)
    if left:
        raise ConflictMarkersLeft(left)
    return dataclasses.replace(guard, base_deletions_ref=refs.base)
