"""Проекты: CRUD, архив, репозитории, пользователи (расщепление settings.py, B1)."""

from __future__ import annotations

from domain.model.validators import DomainError
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from repository.models import Project, User
from sqlalchemy.ext.asyncio import AsyncSession
from usecase.settings import projects as projects_uc

from api._params import uuid_or_400
from api.deps import get_actor, get_session
from api.middleware.errors import ApiError

router = APIRouter()


# ---------- проекты ----------


class ProjectIn(BaseModel):
    name: str | None = None
    mnemonic: str | None = None
    path: str | None = None
    baseBranch: str | None = None
    description: str | None = None
    commandPolicyMode: str | None = None
    model_config = ConfigDict(extra="forbid")


@router.get("/projects")
async def projects_list(
    session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    import sqlalchemy as sa
    from repository.models import Task

    # Состояние конвейера (СТ FNR_17 §4.5.2.5): пауза с автором (автор мог быть
    # удалён — SET NULL) и состояние пути читаются из базы без обращений к ФС
    rows = (
        await session.execute(
            sa.select(Project, User.name)
            .outerjoin(User, User.id == Project.paused_by)
            .order_by(Project.mnemonic)
        )
    ).all()
    # открытые задачи: все типы, статусы не терминальные по flow-версии самой
    # задачи (решение владельца 28.10.2026 — жёсткий список done/canceled
    # ломал счётчик при кастомных статусных моделях)
    from repository.flow_queries import current_flow_version_sq
    from repository.models import FlowStatus

    fs = FlowStatus.__table__
    counts = dict(
        (
            await session.execute(
                sa.select(Project.mnemonic, sa.func.count(Task.id))
                .join(Task, Task.project_id == Project.id)
                .outerjoin(
                    fs,
                    sa.and_(
                        fs.c.flow_version_id == current_flow_version_sq(Task.task_type_id),
                        fs.c.status_key == Task.status_key,
                    ),
                )
                .where(sa.or_(fs.c.is_terminal.is_(None), fs.c.is_terminal.is_(False)))
                .group_by(Project.mnemonic)
            )
        ).all()
    )
    return [
        {
            "id": str(p.id),
            "name": p.name,
            "mnemonic": p.mnemonic,
            "path": p.path,
            "baseBranch": p.base_branch,
            "isArchived": p.is_archived,
            "description": p.description,
            "openCount": counts.get(p.mnemonic, 0),
            # Состояние конвейера (СТ FNR_17 §4.5.2.5)
            "isPaused": p.paused,
            "pausedAt": p.paused_at.isoformat() if p.paused_at else None,
            "pausedBy": author_name,
            "pauseReason": p.pause_reason,
            "pathStatus": p.path_status,
            "pathDetail": p.path_detail,
            "commandPolicyMode": getattr(p, "command_policy_mode", None) or "",
        }
        for p, author_name in rows
    ]


@router.get("/projects/passports")
async def projects_passports(
    session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    """Состояние паспорта проверки каждого проекта (СТ FNR-22 4.2.1, UI 5.3):
    filled | missing | error — читается из основной копии; список проектов
    остаётся без обращений к ФС (СТ FNR_17 §4.5.2.5), паспорта — отдельно."""
    import asyncio

    import sqlalchemy as sa
    from infrastructure.passport import passport_state
    from infrastructure.paths import host_to_container

    rows = (await session.execute(sa.select(Project.id, Project.path))).all()
    out = {}
    for pid, path in rows:
        state = (
            await asyncio.to_thread(passport_state, host_to_container(path))
            if path
            else {"state": "missing", "reason": "у проекта нет пути"}
        )
        out[str(pid)] = state
    return out


@router.post("/projects")
async def projects_create(
    payload: ProjectIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    try:
        p = await projects_uc.create_project(
            session,
            projects_uc.ProjectInput(
                name=payload.name or "",
                mnemonic=payload.mnemonic or "",
                path=payload.path or "",
                base_branch=payload.baseBranch or "main",
                description=payload.description,
                command_policy_mode=payload.commandPolicyMode,
            ),
        )
    except DomainError as err:
        raise ApiError(400, err.message, tech=err.tech)
    return {"id": str(p.id), "mnemonic": p.mnemonic}


@router.patch("/projects/{project_id}")
async def projects_update(
    project_id: str,
    payload: ProjectIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):

    try:
        await projects_uc.update_project(
            session, uuid_or_400(project_id), payload.model_dump(exclude_unset=True)
        )
    except DomainError as err:
        raise ApiError(400, err.message)
    return {"ok": True}


@router.post("/projects/{project_id}/archive")
async def projects_archive(
    project_id: str,
    archived: bool = True,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):

    try:
        await projects_uc.set_archived(session, uuid_or_400(project_id), archived)
    except DomainError as err:
        raise ApiError(400, err.message)
    return {"ok": True}


class ProjectPauseIn(BaseModel):
    paused: bool
    reason: str | None = None
    model_config = ConfigDict(extra="forbid")


@router.post("/projects/{project_id}/pause")
async def projects_pause(
    project_id: str,
    payload: ProjectPauseIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Пауза одного проекта (СТ FNR_17 §4.5.1.5). DomainError не перехватываем:
    глобальный обработчик отдаёт 400 с полем (перехват как в archive терял бы
    field у отказа «причина длиннее 500»)."""
    return await projects_uc.set_paused(
        session,
        uuid_or_400(project_id),
        actor.id,
        paused=payload.paused,
        reason=payload.reason,
    )


class ProjectDeleteIn(BaseModel):
    """Тело удаления (СТ FNR_17 §4.7.3.4): confirm — мнемоника проекта
    (регистр не учитывается), acknowledgeCrossProject — отметка обработки
    межпроектных связей (обязательна при их наличии, иначе игнорируется)."""

    confirm: str | None = None
    acknowledgeCrossProject: bool | None = None
    model_config = ConfigDict(extra="forbid")


@router.delete("/projects/{project_id}")
async def projects_delete(
    project_id: str,
    payload: ProjectDeleteIn | None = None,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Удаление проекта (СТ FNR_17 §4.7.3): остановка агентов (демон 4.3.1) →
    экспорт среза в файл → каскадное удаление. Тело опционально в схеме:
    отсутствие confirm проверяет сценарий — «нет подтверждения» отвечает 400
    канона, а не 422 pydantic; DELETE без тела с мусорным UUID остаётся 400
    (test_uuid_garbage_is_400_not_500). Коды: 400 — не UUID/не найден/
    мнемоника; 409 — межпроектные связи без отметки; 500 — экспорт не записан
    или откат посреди каскада; 503 — агенты не остановились за 75 с."""
    try:
        return await projects_uc.delete_project(
            session,
            uuid_or_400(project_id),
            actor_id=actor.id,
            actor_name=actor.name,
            confirm=payload.confirm if payload is not None else None,
            acknowledge_cross_project=(
                bool(payload.acknowledgeCrossProject) if payload is not None else False
            ),
        )
    except DomainError as err:
        raise ApiError(400, err.message, tech=err.tech)
    except projects_uc.ProjectDeleteError as err:
        raise ApiError(err.status_code, err.message, tech=err.tech)


@router.get("/projects/{project_id}/delete-preview")
async def projects_delete_preview(
    project_id: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    """Предпросмотр удаления проекта (СТ FNR_17 §4.7.2): масштаб удаления
    и межпроектные связи; только чтение — ни ФС, ни данных не меняет
    (диалог UI — 5.4.1, сценарий удаления — 4.7.3)."""
    try:
        return await projects_uc.delete_preview(session, uuid_or_400(project_id))
    except DomainError as err:
        raise ApiError(400, err.message)


@router.get("/projects/{key}/repos")
async def project_repos(
    key: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    """Git-репозитории внутри папки проекта (мультирепозиторий, решение
    владельца 29.10.2026). Корень-репозиторий (если проект — одиночный репо)
    возвращается первым с repoPath=null."""
    from pathlib import Path

    import sqlalchemy as sa

    proj = None
    if key.upper() == key and len(key) <= 10:  # мнемоника
        proj = (
            await session.execute(sa.select(Project).where(Project.mnemonic == key.upper()))
        ).scalar_one_or_none()
    if proj is None:
        try:
            proj = await session.get(Project, uuid_or_400(key))
        except ValueError:
            proj = None
    if proj is None:
        raise ApiError(404, f"Проект {key!r} не найден")

    from infrastructure.paths import host_to_container

    root = Path(host_to_container(proj.path))
    repos: list[dict] = []
    if (root / ".git").exists():
        repos.append({"label": f"{proj.name} (корень)", "repoPath": None})
    try:
        for child in sorted(root.iterdir()):
            if child.is_dir() and (child / ".git").exists():
                repos.append({"label": child.name, "repoPath": child.name})
    except OSError:
        pass
    return {"repos": repos}


@router.get("/users")
async def users_list(
    session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    """Единый список людей и агентов (ФТ-ah-72) — матрица назначений и адресаты."""
    import sqlalchemy as sa

    rows = (
        (
            await session.execute(
                sa.select(User)
                .where(User.is_service.is_(False))
                .order_by(User.user_type, User.name)
            )
        )
        .scalars()
        .all()
    )
    return [
        {"id": str(u.id), "name": u.name, "userType": u.user_type, "isChatBot": u.is_chat_bot}
        for u in rows
    ]
