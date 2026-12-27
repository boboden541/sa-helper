"""Проекты: создание/правка/архив/удаление (ФТ-ah-46, ФТ-ah-47)."""

from __future__ import annotations

import logging
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from domain.model.validators import DomainError
from repository.flow_queries import current_flow_version_sq
from repository.models import (
    AppSetting,
    Checklist,
    ChecklistItem,
    Chronicle,
    DeadMnemonic,
    FlowStatus,
    Notification,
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
    command_policy_mode: str | None = None


_VALID_POLICY_MODES = {"auto", "interactive", "enforce", "off"}


def _clean_policy_mode(raw: str | None) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if not val:
        return None
    if val not in _VALID_POLICY_MODES:
        raise DomainError(
            "Режим политики команд: auto, interactive, enforce, off или пусто (глобальный)",
            field="commandPolicyMode",
        )
    return val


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
        command_policy_mode=_clean_policy_mode(data.command_policy_mode),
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
    if "commandPolicyMode" in fields:
        project.command_policy_mode = _clean_policy_mode(fields["commandPolicyMode"])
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
    from infrastructure.wakeup import notify_daemon

    await notify_daemon(session, f"project_pause:{project.mnemonic}:{paused}")
    await record_and_commit(
        session,
        actor_id,
        "project",
        summary,
        [{"field": "paused", "old": old, "new": project.paused}],
    )
    return {"ok": True, "paused": paused, "stopRequested": stop_requested}


# Предел ожидания остановки агентов (СТ §4.7.3.2 п.5): константа сценария,
# НЕ настраивается — с запасом меньше таймаута прокси (nginx 300 с,
# frontend/nginx.conf:24) и лимита запроса
STOP_WAIT_SECONDS = 75
_POLL_INTERVAL_SECONDS = 1.0

# Причина паузы проекта при удалении (СТ §4.7.3.2 п.4)
DELETE_PAUSE_REASON = "удаление проекта"


class ProjectDeleteError(Exception):
    """Ошибка сценария удаления с готовым HTTP-образом: контроллер отдаёт
    ApiError(status_code, message, tech) (GR-4: 409/500/503 поднимаются
    вручную; DomainError остаётся для 400)."""

    def __init__(self, status_code: int, message: str, tech: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.tech = tech


async def _pause_for_delete(session: AsyncSession, project: Project, actor_id: uuid.UUID) -> None:
    """Шаг 1 (СТ §4.7.3.2 п.4) — ОДНА транзакция (commit делает сценарий ДО
    ожидания): пауза проекта с причиной «удаление проекта» по образцу
    set_paused — 4 поля согласованно (CHECK ck_project_pause_state), автор —
    актор запроса; + признак project_deleting ВСЕМ незавершённым прогонам
    задач проекта (без фильтра чат/не-чат — п.4 канона; chat-прогон демон не
    останавливает — риск 10 досье). Запрос на остановку, хронику и закрытие
    прогонов делает демон 4.3.1 (читает project_deleting — stops.py:77,147),
    сценарий остановку не дублирует. Журнал не пишется: журнал получает одну
    запись об удалении в шаге 4f."""
    import datetime as dt

    project.paused = True
    project.paused_at = dt.datetime.now(dt.timezone.utc)
    project.paused_by = actor_id
    project.pause_reason = DELETE_PAUSE_REASON
    await session.execute(
        sa.update(TaskRun)
        .where(
            TaskRun.finished_at.is_(None),
            TaskRun.task_id.in_(sa.select(Task.id).where(Task.project_id == project.id)),
        )
        .values(project_deleting=True)
    )


def _unfinished_runs_count(project_id: uuid.UUID):
    return (
        sa.select(sa.func.count())
        .select_from(TaskRun)
        .join(Task, Task.id == TaskRun.task_id)
        .where(Task.project_id == project_id, TaskRun.finished_at.is_(None))
    )


async def _wait_runs_stopped(project_id: uuid.UUID) -> int:
    """Шаг 2 (СТ §4.7.3.2 п.5) — ожидание факта остановки, не дольше
    STOP_WAIT_SECONDS. Поллинг АСИНХРОННЫЙ (await asyncio.sleep, не time.sleep):
    бэкенд работает одним воркером (Dockerfile.backend:29-33), time.sleep
    заморозил бы ВСЕ запросы (риск 1). Каждая итерация — короткая сессия из
    get_sessionmaker() (образец actor_snapshot, GR-7): request-сессия не держит
    транзакцию на время ожидания (урок idle-in-transaction — stops.py:52-54).
    Условие — у задач проекта не осталось незавершённых прогонов
    (finished_at IS NULL): демон коммитит stopped_at вместе с закрытием
    прогона (stops.py:167-193), а прогон, дошедший до отчёта сам, остановлен
    им самим — ждать его stopped_at не нужно (иначе ложный 503 навсегда:
    stop_requested_at такому прогону не пишется)."""
    import asyncio

    from database import get_sessionmaker

    loop = asyncio.get_running_loop()
    deadline = loop.time() + STOP_WAIT_SECONDS
    query = _unfinished_runs_count(project_id)
    while True:
        async with get_sessionmaker()() as poll_session:
            left = (await poll_session.execute(query)).scalar_one()
        if left == 0:
            return 0
        if loop.time() >= deadline:
            return left
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)


async def _unlink_foreign_tasks(session: AsyncSession, project_id: uuid.UUID, mnemonic: str) -> int:
    """Шаг 4a (решение В-1 от 10.12.2026): отвязать от историй удаляемого
    проекта задачи ДРУГИХ проектов — story_id → NULL (защитная сетка
    fk_task_story_id_task остаётся: «сырое» удаление по-прежнему блокируется) —
    с записью в хронике каждой отвязанной задачи."""
    story = aliased(Task)
    rows = (
        await session.execute(
            sa.select(Task.id, Task.code, story.code.label("story_code"))
            .join(story, story.id == Task.story_id)
            .where(story.project_id == project_id, Task.project_id != project_id)
            .order_by(Task.code)
        )
    ).all()
    if not rows:
        return 0
    await session.execute(
        sa.update(Task).where(Task.id.in_([row.id for row in rows])).values(story_id=None)
    )
    for row in rows:
        session.add(
            Chronicle(
                task_id=row.id,
                event_type="agent",
                author_kind="auto",
                rule_code="project_deleted",
                message=f"Задача отвязана от истории {row.story_code}: проект {mnemonic} удалён",
            )
        )
    return len(rows)


async def _delete_project_notifications(
    session: AsyncSession, project_id: uuid.UUID, mnemonic: str
) -> int:
    """Шаг 4b: уведомления по кодам задач проекта И по мнемонике проекта
    (GR-9: code — код задачи notifications.py:110 или мнемоника
    daemon/scheduler/ticks.py:396-398, provider_or_path_down)."""
    result = await session.execute(
        sa.delete(Notification).where(
            sa.or_(
                Notification.code.in_(sa.select(Task.code).where(Task.project_id == project_id)),
                Notification.code == mnemonic,
            )
        )
    )
    return result.rowcount or 0


async def _delete_project_command_key(session: AsyncSession, project_id: uuid.UUID) -> int:
    """Шаг 4c: ключ разрешённых команд проекта (GR-10, command_policy._key)."""
    from usecase.settings.command_policy import _key

    result = await session.execute(sa.delete(AppSetting).where(AppSetting.key == _key(project_id)))
    return result.rowcount or 0


async def delete_project(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    actor_name: str,
    confirm: str | None,
    acknowledge_cross_project: bool = False,
) -> dict:
    """Удаление проекта (СТ FNR_17 §4.7.3): остановка агентов → экспорт среза
    → каскадное удаление. Мнемоника не переиспользуется (ФТ-ah-47).

    Шаг 1 — пауза проекта с причиной «удаление проекта» + пометки
    project_deleting, одна транзакция с commit ДО ожидания (риск 2): при 503
    пауза и пометки остаются — повторный запрос идемпотентен (§4.7.3.2 п.6–7).
    Шаг 2 — ожидание факта остановки короткими сессиями; не остановились —
    503 «runs_without_stop=N». Шаг 3 — экспорт среза в файл; файл не записан —
    500 без удаления. Шаг 4 — каскад одной транзакцией (отвязка чужих задач
    В-1, чистка уведомлений/ключа команд, dead_mnemonic, журнал); ошибка
    посреди — откат и 500."""
    project = await session.get(Project, project_id)
    if project is None:
        raise DomainError("Проект не найден")
    # подтверждение — мнемоника проекта, регистр не учитывается (§4.7.3.2 п.1)
    if not confirm or confirm.strip().upper() != project.mnemonic:
        raise DomainError("Для удаления введите мнемонику проекта", tech=f"confirm={confirm!r}")
    # межпроектные связи ДО любых записей (§4.7.3.2 п.2–3, риск 6): reиспользую
    # _cross_project предпросмотра 4.7.2 (GR-3), SQL не дублируется
    cross = await _cross_project(session, project_id)
    if any(bool(group) for group in cross.values()) and not acknowledge_cross_project:
        raise ProjectDeleteError(
            409,
            "У проекта есть связи с задачами других проектов — подтвердите их обработку",
            tech="cross_project_unconfirmed",
        )
    # шаг 1: пауза + пометки — commit до ожидания (риск 2)
    await _pause_for_delete(session, project, actor_id)
    await session.commit()
    # шаг 2: ожидание факта остановки (async-поллинг, короткие сессии)
    runs_without_stop = await _wait_runs_stopped(project_id)
    if runs_without_stop:
        raise ProjectDeleteError(
            503,
            "Агенты проекта не остановились за 75 секунд — удаление не выполнено, "
            "проект оставлен на паузе. Повторите позже",
            tech=f"runs_without_stop={runs_without_stop}",
        )
    # шаг 3: экспорт среза — файл целиком до начала удаления (§4.7.3.5)
    counts = await _delete_counts(session, project_id)
    from usecase.settings import project_export

    document = await project_export.build_document(
        session, project, deleted_by=actor_name, counts=counts
    )
    await session.commit()  # закрыть читающую транзакцию до записи файла
    try:
        export_file = project_export.write_document(document, project.mnemonic)
    except OSError as err:
        raise ProjectDeleteError(
            500, "Не удалось сохранить экспорт — удаление отменено", tech=str(err)
        ) from err
    # шаг 4: каскад одной транзакцией (§4.7.3.2 п.9); ошибка посреди — откат
    try:
        unlinked = await _unlink_foreign_tasks(session, project_id, project.mnemonic)
        await _delete_project_notifications(session, project_id, project.mnemonic)
        await _delete_project_command_key(session, project_id)
        stopped_runs = (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRun)
                .join(Task, Task.id == TaskRun.task_id)
                .where(Task.project_id == project_id, TaskRun.project_deleting.is_(True))
            )
        ).scalar_one()
        await session.delete(project)  # связанные записи — каскадом (миграция 0026)
        session.add(DeadMnemonic(mnemonic=project.mnemonic))
        from usecase.journal.settings_journal import record

        await record(
            session,
            actor_id,
            "project",
            f"Проект {project.mnemonic} удалён: задач {counts['tasks']}, "
            f"прогонов {counts['runs']}, остановлено {stopped_runs}, "
            f"отвязано чужих задач {unlinked}; экспорт: {export_file}",
            [{"field": "project", "old": project.mnemonic, "new": None}],
        )
        await session.commit()
    except Exception as err:  # noqa: BLE001 — любой сбой посреди откатывает всё
        await session.rollback()
        raise ProjectDeleteError(
            500, "Не удалось удалить проект — изменения отменены", tech=str(err)
        ) from err
    # FNR-22 4.3.1 п.11: версии вложений уходят вместе с задачами (строки — каскадом)
    from usecase.attachment.service import remove_project_store

    try:
        remove_project_store(project.path)
    except OSError:  # хранилище — не данные трекера: сбой уборки не отменяет удаление
        logging.getLogger("api").warning(
            "attachments store cleanup failed for %s", project.mnemonic, exc_info=True
        )
    return {
        "ok": True,
        "deleted": {
            "mnemonic": project.mnemonic,
            "tasks": counts["tasks"],
            "runs": counts["runs"],
            "stoppedRuns": stopped_runs,
            "exportFile": export_file,
        },
    }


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
