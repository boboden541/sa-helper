"""Проекты: создание/правка/архив/удаление (ФТ-ah-46, ФТ-ah-47)."""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from domain.model.validators import DomainError
from repository.flow_queries import current_flow_version_sq
from repository.models import (
    Checklist,
    ChecklistItem,
    Chronicle,
    DeadMnemonic,
    FlowStatus,
    Project,
    PsiDocument,
    Task,
    TaskRelation,
    TaskRun,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

MNEMONIC_RE = re.compile(r"^[A-Z0-9]{2,10}$")


@dataclass
class ProjectInput:
    name: str
    mnemonic: str
    path: str
    base_branch: str = "main"
    description: str | None = None


def prepare_path(path: str) -> str:
    """Рабочая директория проекта — любая на диске (решение владельца 26.10.2026):
    указанную папку создаём, если её нет; существующие репозиторий/мультирепозиторий
    не трогаем; новой директории даём git-репозиторий с начальным коммитом, чтобы
    ветки задач и worktree агентов работали сразу."""
    import subprocess

    from infrastructure.paths import expand_host, host_to_container

    # в БД и на экране — путь КАК НА КОМПЬЮТЕРЕ; контейнерный — только для FS-операций
    user_path = Path(expand_host(path))
    p = Path(host_to_container(str(user_path)))
    if p.exists() and not p.is_dir():
        raise DomainError(
            f"Путь указывает на файл, а не на директорию: {p}", tech="path is a file", field="path"
        )
    if not p.exists():
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            raise DomainError(
                f"Не удалось создать директорию {p}: {err}", tech=str(err), field="path"
            )
    if not os.access(p, os.W_OK):
        raise DomainError(f"Директория не для записи: {p}", tech="no write access", field="path")

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=p, capture_output=True, text=True)

    if git("rev-parse", "--git-dir").returncode != 0:
        init = git("init", "--initial-branch", "main")
        if init.returncode != 0:
            raise DomainError(
                f"git init не удался в {p}: {init.stderr.strip()}", tech=init.stderr, field="path"
            )
        head = git("rev-parse", "--verify", "HEAD")
        if head.returncode != 0:
            git("config", "user.email", "harness@local")  # noqa: F841 — для эффекта
            git("config", "user.name", "AI Harness")  # noqa: F841 — для эффекта
            first = git(
                "commit",
                "--allow-empty",
                "-m",
                "Начальный коммит: рабочая директория проекта AI-Harness",
            )
            if first.returncode != 0:
                raise DomainError(
                    f"Не удалось создать начальный коммит в {p}: {first.stderr.strip()}",
                    tech=first.stderr,
                    field="path",
                )
    return str(user_path)


async def create_project(session: AsyncSession, data: ProjectInput) -> Project:
    mnemonic = data.mnemonic.upper()
    if not MNEMONIC_RE.match(mnemonic):
        raise DomainError(
            "Мнемоника: 2–10 символов, ЗАГЛАВНЫЕ латиница и цифры",
            tech=f"mnemonic={mnemonic!r}",
            field="mnemonic",
        )
    if (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(DeadMnemonic)
            .where(DeadMnemonic.mnemonic == mnemonic)
        )
    ).scalar_one():
        raise DomainError(
            f"Мнемоника {mnemonic} принадлежала удалённому проекту и не переиспользуется",
            field="mnemonic",
        )
    if (
        await session.execute(
            sa.select(sa.func.count()).select_from(Project).where(Project.mnemonic == mnemonic)
        )
    ).scalar_one():
        raise DomainError(f"Мнемоника {mnemonic} уже занята", field="mnemonic")
    data.path = prepare_path(data.path)
    project = Project(
        name=data.name.strip()[:64],
        mnemonic=mnemonic,
        path=data.path,
        base_branch=data.base_branch or "main",
        description=data.description,
    )
    session.add(project)
    await session.commit()
    return project


async def update_project(session: AsyncSession, project_id: uuid.UUID, fields: dict) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise DomainError("Проект не найден")
    if "mnemonic" in fields and fields["mnemonic"].upper() != project.mnemonic:
        raise DomainError("Мнемоника неизменна после создания", field="mnemonic")
    if "path" in fields and fields["path"] != project.path:
        # смена пути сбрасывает состояние пути (СТ FNR_17 §4.5.2.2 п.10): прежняя
        # проверка демона относилась к старому пути — новая ждёт ближайшего тика
        # (4.2.1, daemon/path_check.py); сброс только ПОСЛЕ успешного prepare_path,
        # отказ правки состояние не меняет
        project.path = prepare_path(fields["path"])
        project.path_status = "unknown"
        project.path_checked_at = None
        project.path_detail = None
    if "name" in fields and fields["name"]:
        project.name = fields["name"].strip()[:64]
    if "description" in fields:
        project.description = fields["description"]
    if "baseBranch" in fields and fields["baseBranch"]:
        project.base_branch = fields["baseBranch"]
    await session.commit()
    return project


async def set_archived(session: AsyncSession, project_id: uuid.UUID, archived: bool) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise DomainError("Проект не найден")
    project.is_archived = archived
    await session.commit()
    return project


async def set_paused(
    session: AsyncSession,
    project_id: uuid.UUID,
    actor_id: uuid.UUID,
    *,
    paused: bool,
    reason: str | None,
) -> dict:
    """Пауза одного проекта (СТ FNR_17 §4.5.1.2.3–5): признак, время, автор и
    причина + запись журнала с сущностью «проект». Прогоны не закрываются —
    остановку выполняет демон (4.3.1); возвращается число незавершённых
    не-чат прогонов задач проекта. Архив не проверяется: пауза на общих
    основаниях (СТ §4.5.1.2.8)."""
    import datetime as dt

    from repository.models import Task, TaskRun, User

    from usecase.journal.settings_journal import record_and_commit

    project = await session.get(Project, project_id)
    if project is None:
        raise DomainError("Проект не найден")  # → 400 (AC-4.5.1.5)
    if reason is not None and len(reason) > 500:
        # отказ с указанием поля (СТ §4.5.1.2.9, AC-4.5.1.6)
        raise DomainError("Причина длиннее 500 знаков", field="reason")
    old = project.paused
    if paused:
        project.paused = True
        project.paused_at = dt.datetime.now(dt.timezone.utc)
        project.paused_by = actor_id  # автор — человек, от имени которого запрос (СТ §4.5.1.5)
        project.pause_reason = reason
        summary = f"Проект {project.mnemonic} приостановлен: {reason or 'причина не указана'}"
    else:
        # CHECK ck_project_pause_state требует согласованности — все 4 поля
        # меняются до commit (paused=false ↔ paused_at IS NULL)
        project.paused = False
        project.paused_at = None
        project.paused_by = None
        project.pause_reason = None
        summary = f"Проект {project.mnemonic} возобновлён"
    # stopRequested: при установке — счёт незавершённых не-чат прогонов задач
    # проекта; при снятии — всегда 0 (решение досье §3.7, AC-4.5.1.2-стиль)
    stop_requested = 0
    if paused:
        stop_requested = (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRun)
                .join(Task, Task.id == TaskRun.task_id)
                .join(User, User.id == TaskRun.agent_id)
                .where(
                    TaskRun.finished_at.is_(None),
                    Task.project_id == project_id,
                    User.is_chat_bot.is_(False),
                )
            )
        ).scalar_one()
    await record_and_commit(
        session,
        actor_id,
        "project",
        summary,
        [{"field": "paused", "old": old, "new": project.paused}],
    )
    return {"ok": True, "paused": paused, "stopRequested": stop_requested}


async def delete_project(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Жёсткое удаление — только без задач; мнемоника не переиспользуется (ФТ-ah-47)."""
    project = await session.get(Project, project_id)
    if project is None:
        raise DomainError("Проект не найден")
    tasks = (
        await session.execute(
            sa.select(sa.func.count()).select_from(Task).where(Task.project_id == project_id)
        )
    ).scalar_one()
    if tasks:
        raise DomainError(
            f"Удаление невозможно: у проекта {tasks} задач — используйте архивирование"
        )
    session.add(DeadMnemonic(mnemonic=project.mnemonic))
    await session.delete(project)
    await session.commit()


async def delete_preview(session: AsyncSession, project_id: uuid.UUID) -> dict:
    """Предпросмотр удаления проекта (СТ FNR_17 §4.7.2, контракт §4.7.2.4):
    масштаб (7 чисел) и межпроектные связи (4 группы). Только чтение — ни ФС,
    ни данных не меняет; экспорт/остановку делает сценарий удаления (§4.7.3).
    Проекта нет — DomainError «Проект не найден» (API отвечает 400)."""
    project = await session.get(Project, project_id)
    if project is None:
        raise DomainError("Проект не найден")
    cross = await _cross_project(session, project_id)
    return {
        "project": {
            "id": str(project.id),
            "mnemonic": project.mnemonic,
            "name": project.name,
            "path": project.path,
        },
        "counts": await _delete_counts(session, project_id),
        "crossProject": cross,
        # признак вычисляет сервис по группам: непуста хотя бы одна
        "hasCrossProject": any(bool(group) for group in cross.values()),
    }


async def _delete_counts(session: AsyncSession, project_id: uuid.UUID) -> dict:
    """7 чисел масштаба удаления (СТ §4.7.2.4). openTasks — в не терминальных
    статусах по АКТУАЛЬНОЙ версии flow типа задачи (решение владельца
    28.10.2026, образец контроллера projects_list); psiDocuments — по ИСТОРИЯМ
    проекта; activeRuns — прогоны без finished_at."""
    fs = FlowStatus.__table__
    rel_from = aliased(Task)
    rel_to = aliased(Task)
    return {
        "tasks": await session.scalar(
            sa.select(sa.func.count()).select_from(Task).where(Task.project_id == project_id)
        ),
        "openTasks": await session.scalar(
            sa.select(sa.func.count())
            .select_from(Task)
            .outerjoin(
                fs,
                sa.and_(
                    fs.c.flow_version_id == current_flow_version_sq(Task.task_type_id),
                    fs.c.status_key == Task.status_key,
                ),
            )
            .where(
                Task.project_id == project_id,
                sa.or_(fs.c.is_terminal.is_(None), fs.c.is_terminal.is_(False)),
            )
        ),
        "runs": await session.scalar(
            sa.select(sa.func.count())
            .select_from(TaskRun)
            .join(Task, Task.id == TaskRun.task_id)
            .where(Task.project_id == project_id)
        ),
        "chronicle": await session.scalar(
            sa.select(sa.func.count())
            .select_from(Chronicle)
            .join(Task, Task.id == Chronicle.task_id)
            .where(Task.project_id == project_id)
        ),
        "psiDocuments": await session.scalar(
            sa.select(sa.func.count())
            .select_from(PsiDocument)
            .join(Task, Task.id == PsiDocument.story_id)
            .where(Task.project_id == project_id)
        ),
        # «хотя бы одна задача в проекте» — обе стороны считаются (с обеих сторон)
        "relations": await session.scalar(
            sa.select(sa.func.count())
            .select_from(TaskRelation)
            .join(rel_from, TaskRelation.from_task == rel_from.id)
            .join(rel_to, TaskRelation.to_task == rel_to.id)
            .where(sa.or_(rel_from.project_id == project_id, rel_to.project_id == project_id))
        ),
        "activeRuns": await session.scalar(
            sa.select(sa.func.count())
            .select_from(TaskRun)
            .join(Task, Task.id == TaskRun.task_id)
            .where(Task.project_id == project_id, TaskRun.finished_at.is_(None))
        ),
    }


async def _cross_project(session: AsyncSession, project_id: uuid.UUID) -> dict:
    """4 группы межпроектных связей (СТ §4.7.2.5); всегда в ответе, даже пустые
    (§4.7.2.1 п.3). Направление связи (группа a) вычисляет сервис: outgoing —
    ребро исходит от задачи проекта, incoming — указывает на неё; связи с обеими
    задачами в проекте в группу не входят (они внутри проекта — counts.relations).
    Пункт ПСИ с обеими ссылками на задачи проекта даёт две записи (bug_task и
    coverage) — семантика JOIN t.id IN (bug_task_id, linked_task_id)."""
    # a) связи задач с РОВНО одной стороной в удаляемом проекте
    from_task_a = aliased(Task)
    to_task_a = aliased(Task)
    proj_from = aliased(Project)
    proj_to = aliased(Project)
    mine = from_task_a.project_id == project_id
    rel_rows = (
        await session.execute(
            sa.select(
                TaskRelation.id,
                TaskRelation.kind,
                sa.case((mine, from_task_a.code), else_=to_task_a.code),
                sa.case((mine, to_task_a.code), else_=from_task_a.code),
                sa.case((mine, to_task_a.title), else_=from_task_a.title),
                sa.case((mine, proj_to.mnemonic), else_=proj_from.mnemonic),
                sa.case((mine, "outgoing"), else_="incoming"),
            )
            .join(from_task_a, TaskRelation.from_task == from_task_a.id)
            .join(to_task_a, TaskRelation.to_task == to_task_a.id)
            .join(proj_from, proj_from.id == from_task_a.project_id)
            .join(proj_to, proj_to.id == to_task_a.project_id)
            .where(
                sa.or_(
                    sa.and_(mine, to_task_a.project_id != project_id),
                    sa.and_(
                        to_task_a.project_id == project_id, from_task_a.project_id != project_id
                    ),
                )
            )
            .order_by(from_task_a.code, to_task_a.code)
        )
    ).all()

    # b) задачи других проектов в историях удаляемого проекта
    story_b = aliased(Task)
    child_b = aliased(Task)
    proj_child = aliased(Project)
    outside_children = (
        await session.execute(
            sa.select(child_b.code, child_b.title, proj_child.mnemonic, story_b.code)
            .join(story_b, story_b.id == child_b.story_id)
            .join(proj_child, proj_child.id == child_b.project_id)
            .where(
                story_b.project_id == project_id,
                child_b.project_id != project_id,
            )
            .order_by(child_b.code)
        )
    ).all()

    # c) задачи удаляемого проекта в историях других проектов
    story_c = aliased(Task)
    proj_story_c = aliased(Project)
    outside_stories = (
        await session.execute(
            sa.select(Task.code, story_c.code, proj_story_c.mnemonic)
            .join(story_c, story_c.id == Task.story_id)
            .join(proj_story_c, proj_story_c.id == story_c.project_id)
            .where(Task.project_id == project_id, story_c.project_id != project_id)
            .order_by(Task.code)
        )
    ).all()

    # d) пункты ПСИ историй ДРУГИХ проектов, ссылающиеся на задачи проекта
    item_d = ChecklistItem.__table__
    cl_d = Checklist.__table__
    story_d = aliased(Task)
    linked_d = aliased(Task)
    proj_story_d = aliased(Project)
    psi_links = (
        await session.execute(
            sa.select(
                story_d.code,
                proj_story_d.mnemonic,
                item_d.c.position,
                sa.case((item_d.c.bug_task_id == linked_d.id, "bug_task"), else_="coverage"),
                linked_d.code,
            )
            .select_from(item_d)
            .join(cl_d, cl_d.c.id == item_d.c.checklist_id)
            .join(story_d, story_d.id == cl_d.c.task_id)
            .join(
                linked_d,
                sa.or_(linked_d.id == item_d.c.bug_task_id, linked_d.id == item_d.c.linked_task_id),
            )
            .join(proj_story_d, proj_story_d.id == story_d.project_id)
            .where(
                cl_d.c.kind == "psi",
                linked_d.project_id == project_id,
                story_d.project_id != project_id,
            )
            .order_by(story_d.code, item_d.c.position, linked_d.code)
        )
    ).all()

    return {
        "relations": [
            {
                "id": str(row[0]),
                "kind": row[1],
                "task": row[2],
                "otherTask": row[3],
                "otherTaskTitle": row[4],
                "otherProject": row[5],
                "direction": row[6],
            }
            for row in rel_rows
        ],
        "storyChildrenOutside": [
            {
                "task": row[0],
                "taskTitle": row[1],
                "otherProject": row[2],
                "story": row[3],
            }
            for row in outside_children
        ],
        "tasksInOutsideStories": [
            {"task": row[0], "story": row[1], "storyProject": row[2]} for row in outside_stories
        ],
        "psiLinks": [
            {
                "story": row[0],
                "storyProject": row[1],
                "itemPosition": row[2],
                "linkKind": row[3],
                "task": row[4],
            }
            for row in psi_links
        ],
    }
