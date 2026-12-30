"""Печать верификации дельты (концепт «печать», 13.12.2026).

Ревью/QA одобряют не задачу, а конкретную дельту ветки: печать фиксирует
HEAD ветки на момент одобрения. Пока продуктовые файлы с этого коммита не
менялись, статусы ревью/теста проходят без агентов (fast-path тика демона).
Инфраструктурные касания — документация, .harness, *.md — печать сохраняют:
AH-293 сожгла семь кругов ревью на APPROVED-коде из-за merge-догонов и
lint-фиксов. Продуктовый коммит печать сжигает — этапы идут как прежде.

Границы продукта консервативны: всё, что не признано инфраструктурой явно,
считается продуктом. Слияния main приходят merge-коммитами и исключаются
(--no-merges) — догон main печати не сжигает.

FNR-22 4.1.3: исключение — файлы интерфейса. Вид экрана зависит от общих
стилей и компонентов, которые меняют соседи: догон ветки истории/main,
принёсший файл из маски интерфейса (настройка stamps.ui_mask), печати и
пере-использование проверок сжигает (AH-387: «дельта нулевая» после чужих стилей).
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import uuid

import sqlalchemy as sa
from infrastructure.git.worktree import GitError, _git
from repository.models import AppSetting, Project, TaskStamp
from sqlalchemy.ext.asyncio import AsyncSession

# инфраструктура: документация, служебные каталоги конвейера, markdown
INFRA_PREFIXES = ("sa_documentation/", ".harness/")
INFRA_SUFFIXES = (".md",)
INFRA_NAMES = {"changelog.md", "license", ".gitignore"}

# вид печати «checks» — пере-использование зелёных пачек (СТ FNR-19 4.2.1):
# head_commit = «<HEAD ветки>:<отпечаток грязной продуктовой части>»
CHECKS_STAMP_KIND = "checks"

# FNR-22 4.1.3: маска файлов интерфейса — догон, принёсший такой файл, сжигает
# печати; значение — JSON-список glob или строки через запятую/перевод строки,
# «[]» отключает правило
UI_MASK_KEY = "stamps.ui_mask"
UI_MASK_DEFAULT = ("**/frontend/**", "frontend/**")


def parse_ui_mask(value: str | None) -> tuple[str, ...]:
    if value is None:
        return UI_MASK_DEFAULT
    text = value.strip()
    if not text:
        return UI_MASK_DEFAULT
    try:
        data = json.loads(text)
    except ValueError:
        data = [part for chunk in text.splitlines() for part in chunk.split(",")]
    if isinstance(data, str):
        data = [data]
    if not isinstance(data, list):
        return UI_MASK_DEFAULT
    return tuple(str(g).strip() for g in data if str(g).strip())


async def ui_mask(session: AsyncSession, project_root: str | None = None) -> tuple[str, ...]:
    """Маска интерфейса: паспорт проверки проекта (FNR-22 4.1.3 п. 1, 4.2.1) —
    иначе настройка конвейера stamps.ui_mask."""
    if project_root:
        from infrastructure.passport import PassportError, load_passport

        try:
            passport = load_passport(project_root)
        except PassportError:
            passport = None
        if passport is not None and passport.ui_mask is not None:
            return passport.ui_mask
    value = (
        await session.execute(sa.select(AppSetting.value).where(AppSetting.key == UI_MASK_KEY))
    ).scalar_one_or_none()
    return parse_ui_mask(value)


def in_ui_mask(path: str, globs: tuple[str, ...]) -> bool:
    p = (path or "").strip().lstrip("./")
    return any(fnmatch.fnmatch(p, g.replace("**", "*")) for g in globs)


def is_infra_path(path: str) -> bool:
    p = (path or "").strip().lower().lstrip("./")
    if not p:
        return True
    if p.startswith(INFRA_PREFIXES):
        return True
    if p.endswith(INFRA_SUFFIXES):
        return True
    return p.rsplit("/", 1)[-1] in INFRA_NAMES


def _checks_mask(path: str) -> bool:
    """Маска дельты проверок: документация не перезапускает проверки, а правка
    декларации (.harness/checks.json) — продукт (новый состав проверок). Отчёты
    проверок (.harness/reports: log.txt, случаи, снимки) — выход демона, не продукт."""
    if (path or "").strip().lower().removeprefix("./").startswith(".harness/reports/"):
        return True
    if (path or "").strip().lower().lstrip("./").startswith(".harness/"):
        return False
    return is_infra_path(path)


async def _branch_root(session: AsyncSession, task) -> str | None:
    """Корень git-репозитория задачи (как в _merge_before_done); нет репо — None."""
    from pathlib import Path

    from infrastructure.paths import host_to_container, task_repo_root

    project = await session.get(Project, task.project_id)
    if project is None or not project.path:
        return None
    if not task.repo_path and not (Path(host_to_container(project.path)) / ".git").exists():
        return None
    return host_to_container(task_repo_root(project.path, task.repo_path))


async def mint_stamp(
    session: AsyncSession, task, kind: str, report_version: int | None = None
) -> TaskStamp | None:
    """Зачёт: HEAD ветки task/<код> на момент одобрения. Нет ветки (работа в
    основной) — печатей нет, этапы идут как прежде. Прежняя активная печать
    того же вида снимается."""
    root = await _branch_root(session, task)
    if root is None:
        return None
    branch = f"task/{task.code}"
    try:
        head = (await _git(["rev-parse", "--short", f"refs/heads/{branch}"], cwd=root)).strip()
    except GitError:
        return None
    if not head:
        return None
    now = dt.datetime.now(dt.timezone.utc)
    await session.execute(
        sa.update(TaskStamp)
        .where(
            TaskStamp.task_id == task.id,
            TaskStamp.kind == kind,
            TaskStamp.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    stamp = TaskStamp(task_id=task.id, kind=kind, head_commit=head, report_version=report_version)
    session.add(stamp)
    return stamp


async def active_stamp(session: AsyncSession, task_id: uuid.UUID, kind: str) -> TaskStamp | None:
    return (
        await session.execute(
            sa.select(TaskStamp).where(
                TaskStamp.task_id == task_id,
                TaskStamp.kind == kind,
                TaskStamp.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()


async def _own_work_touches_ui(session: AsyncSession, task, root, branch: str, globs) -> bool:
    """Свой вклад задачи относительно родителя (ветка истории или база) задевает
    интерфейс. Чужие стили меняют вид только тех задач, что сами правят интерфейс:
    задаче бэкенда догон фронтенда печать не сжигает."""
    from usecase.task.git_refs import branch_names

    parent = (await branch_names(session, task)).story_branch
    if not parent:
        project = await session.get(Project, task.project_id)
        parent = (project.base_branch if project else None) or "main"
    try:
        base = (await _git(["merge-base", parent, f"refs/heads/{branch}"], cwd=root)).strip()
        own = await _git(["diff", "--name-only", base, f"refs/heads/{branch}"], cwd=root)
    except GitError:
        return True  # родителя не определить — осторожно: считаем задачу интерфейсной
    return any(in_ui_mask(f, globs) for f in own.splitlines() if f.strip())


async def product_files_since(
    session: AsyncSession, task, head_commit: str, mask=None
) -> list[str]:
    """Продуктовые файлы, изменённые на ветке с момента зачёта. Merge-коммиты
    (догон main) исключаются — печать сжигает только СВОЯ продуктовая работа,
    кроме принесённых догоном файлов маски интерфейса (FNR-22 4.1.3).
    mask(путь)→True — файл не считается продуктом (маска проверок _checks_mask:
    документация не перезапускает проверки, СТ FNR-19 4.2.1)."""
    root = await _branch_root(session, task)
    if root is None:
        return ["<нет репозитория>"]
    branch = f"task/{task.code}"
    try:
        out = await _git(
            [
                # --first-parent: только СВОЯ линия ветки. Голый --no-merges
                # видел и влитые коммиты main (второй родитель merge) — догон
                # main сжигал печать (AH-293); merge-коммит исключается, а
                # first-parent не заходит в чужую линию вообще
                "log",
                "--first-parent",
                "--no-merges",
                "--name-only",
                "--format=",
                f"{head_commit}..refs/heads/{branch}",
            ],
            cwd=root,
        )
        # разрешённый вручную конфликт догона — своя продуктовая работа: патч
        # --cc содержит только ханки, отличные от ОБОИХ родителей; у чистого
        # догона он пуст (--name-only так не умеет). AH-388 26.12: правка
        # конфликта ушла в «Готово» печатью без ревью
        combined = await _git(
            [
                "log",
                "--first-parent",
                "--merges",
                "-p",
                "--cc",
                "--format=",
                f"{head_commit}..refs/heads/{branch}",
            ],
            cwd=root,
        )
        out += "\n" + "\n".join(
            ln[len("diff --cc ") :] for ln in combined.splitlines() if ln.startswith("diff --cc ")
        )
        # FNR-22 4.1.3: что принесли догоны (разница merge с первым родителем) —
        # файлы интерфейса сжигают печать, остальное чужое — нет
        globs = await ui_mask(session, str(root))
        if globs:
            brought = await _git(
                [
                    "log",
                    "--first-parent",
                    "--merges",
                    "--diff-merges=first-parent",
                    "--name-only",
                    "--format=",
                    f"{head_commit}..refs/heads/{branch}",
                ],
                cwd=root,
            )
            ui_brought = [f for f in brought.splitlines() if f.strip() and in_ui_mask(f, globs)]
            if ui_brought and await _own_work_touches_ui(session, task, root, branch, globs):
                out += "\n" + "\n".join(ui_brought)
    except GitError:
        # ветку переписали/удалили — зачёту доверять нельзя
        return ["<ветка недоступна>"]
    skip = mask or is_infra_path
    return sorted({f.strip() for f in out.splitlines() if f.strip() and not skip(f)})


async def checks_stamp_fingerprint(cwd) -> tuple[str, str] | None:
    """(HEAD ветки в cwd, отпечаток грязной продуктовой части) для печати
    «checks». None — каталог не git-репозиторий или git недоступен. Документация
    (маска печатей) не входит; .harness/ входит — правка декларации = новый
    состав проверок."""
    from pathlib import Path

    from daemon.checks import dirty_fingerprint

    root = Path(cwd) if cwd else None
    if root is None or not root.is_dir():
        return None
    try:
        head = await _git(["rev-parse", "HEAD"], cwd=root)
    except GitError:
        return None
    dirty = await dirty_fingerprint(root, skip=_checks_mask)
    if dirty is None:
        return None
    return (head or "").strip()[:12], dirty[:16]


async def mint_checks_stamp(session: AsyncSession, task, head: str, dirty: str) -> None:
    """Зелёная пачка демона: фиксирует дельту ветки для пере-использования.
    Прежняя печать «checks» снимается — активна одна (частичный UNIQUE)."""
    now = dt.datetime.now(dt.timezone.utc)
    await session.execute(
        sa.update(TaskStamp)
        .where(
            TaskStamp.task_id == task.id,
            TaskStamp.kind == CHECKS_STAMP_KIND,
            TaskStamp.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    session.add(
        TaskStamp(
            task_id=task.id,
            kind=CHECKS_STAMP_KIND,
            head_commit=f"{head}:{dirty}",
            report_version=None,
        )
    )


async def stamp_valid(session: AsyncSession, task, kind: str) -> TaskStamp | None:
    """Действующая печать: активна И продуктовая дельта с зачёта пуста."""
    stamp = await active_stamp(session, task.id, kind)
    if stamp is None:
        return None
    product = await product_files_since(session, task, stamp.head_commit)
    if product:
        now = dt.datetime.now(dt.timezone.utc)
        stamp.revoked_at = now
        return None
    return stamp
