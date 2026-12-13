"""Экспорт среза удаляемого проекта в JSON-файл (СТ FNR_17 §4.7.3.5, AH-300).

Файл — объект {meta, data}:
- meta: formatVersion (константа 1), project (атрибуты строки project ДО
  удаления), deletedAt (UTC ISO 8601), deletedBy (имя автора запроса),
  counts (7 чисел масштаба из предпросмотра 4.7.2 — считаются сценарием);
- data: по одному срезу {table, rows} на КАЖДУЮ таблицу состава каскада §8.2
  (перечень EXPORT_TABLES; пустой срез допустим). Решения канона:

- строка project дублируется: и в meta.project, и в срезе data[project] —
  «по одному элементу на каждую таблицу» + отдельное требование к meta;
- хроники идут БЕЗ тяжёлого содержимого: таблица chronicle_payload не
  экспортируется вовсе, а из строки chronicle выброшена колонка message
  (риск 3 досье — «chronicle.message-подобные тяжёлые тексты не
  экспортировать»). Ссылка payload_id остаётся: chronicle_payload не
  удаляется каскадом (живёт до ретеншена — AC-4.7.1.1), ссылка не повисает;
- каталог читается из HARNESS_EXPORTS_DIR В МОМЕНТ ВЫЗОВА (не при импорте):
  дефолт /app/host-harness/exports — docker-compose монтирует
  ./.harness:/app/host-harness, поэтому на компьютере это
  ai-harness/.harness/exports/; подмена env в тестах (monkeypatch.setenv)
  работает;
- файл пишется ЦЕЛИКОМ: временный файл в том же каталоге + os.replace —
  частичный файл не считается экспортом (§4.7.3.5 п.4). Чтение срезов — до
  шага удаления (сценарий), запись — после закрытия читающей транзакции.
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import os
import tempfile
import uuid
from pathlib import Path

import sqlalchemy as sa
from repository.models import (
    AppSetting,
    Checklist,
    ChecklistItem,
    Chronicle,
    Notification,
    Project,
    PsiDocument,
    PsiRun,
    PsiRunItem,
    Task,
    TaskArtifact,
    TaskAssignee,
    TaskBranch,
    TaskCheck,
    TaskClaim,
    TaskComment,
    TaskQuestion,
    TaskRelation,
    TaskRun,
    TaskRunLog,
    TaskTag,
    Unknown,
)
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.settings.command_policy import KEY_PREFIX

FORMAT_VERSION = 1
DEFAULT_EXPORTS_DIR = "/app/host-harness/exports"

# Состав каскада §8.2 (СТ §4.7.3.5, имена — фактические таблицы; НЕ
# экспортируются: chat_message, eve_intent, settings_journal,
# chronicle_payload, tag, dead_mnemonic, справочники)
EXPORT_TABLES: tuple[str, ...] = (
    "project",
    "task",
    "task_run",
    "task_run_log",
    "chronicle",
    "task_comment",
    "task_assignee",
    "task_tag",
    "task_artifact",
    "task_relation",
    "task_check",
    "task_claim",
    "unknown",
    "task_question",
    "checklist",
    "checklist_item",
    "task_branch",
    "psi_document",
    "psi_run",
    "psi_run_item",
    "notification",
    "app_setting",
)

# Колонки-исключения по таблицам: тяжёлые тексты в файл не входят (риск 3 досье)
_EXCLUDED_COLUMNS: dict[str, tuple[str, ...]] = {"chronicle": ("message",)}


def exports_dir() -> Path:
    """Каталог экспорта из окружения — читается при каждом вызове."""
    return Path(os.environ.get("HARNESS_EXPORTS_DIR", DEFAULT_EXPORTS_DIR))


def export_filename(mnemonic: str, *, now: dt.datetime | None = None) -> str:
    """<мнемоника>_<ГГГГММДД_ЧЧММСС>.json, время UTC (СТ §4.7.3.2 п.13)."""
    moment = now or dt.datetime.now(dt.timezone.utc)
    return f"{mnemonic}_{moment.strftime('%Y%m%d_%H%M%S')}.json"


def _json_value(value):
    """Значение колонки → JSON-сериализуемое (uuid/дата/десятичное — строкой)."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    return value


def _row_to_dict(row, table: str) -> dict:
    """Строка → атрибуты таблицы на момент удаления (имена колонок — как в схеме)."""
    excluded = _EXCLUDED_COLUMNS.get(table, ())
    return {key: _json_value(value) for key, value in row.items() if key not in excluded}


def _slice_spec(project_id: uuid.UUID, mnemonic: str, task_ids: list, task_codes: list):
    """(таблица, модель, отбор) для всех 22 срезов §4.7.3.5. Отбор уведомлений —
    по кодам задач проекта И по мнемонике (GR-9); app_setting — ровно ключ
    разрешённых команд проекта (GR-10)."""
    run_ids_sq = sa.select(TaskRun.id).where(TaskRun.task_id.in_(task_ids))
    checklist_ids_sq = sa.select(Checklist.id).where(Checklist.task_id.in_(task_ids))
    psi_doc_ids_sq = sa.select(PsiDocument.id).where(PsiDocument.story_id.in_(task_ids))
    psi_run_ids_sq = sa.select(PsiRun.id).where(PsiRun.psi_doc_id.in_(psi_doc_ids_sq))
    return [
        ("project", Project, Project.id == project_id),
        ("task", Task, Task.project_id == project_id),
        ("task_run", TaskRun, TaskRun.task_id.in_(task_ids)),
        ("task_run_log", TaskRunLog, TaskRunLog.run_id.in_(run_ids_sq)),
        ("chronicle", Chronicle, Chronicle.task_id.in_(task_ids)),
        ("task_comment", TaskComment, TaskComment.task_id.in_(task_ids)),
        ("task_assignee", TaskAssignee, TaskAssignee.task_id.in_(task_ids)),
        ("task_tag", TaskTag, TaskTag.task_id.in_(task_ids)),
        ("task_artifact", TaskArtifact, TaskArtifact.task_id.in_(task_ids)),
        (
            "task_relation",
            TaskRelation,
            sa.or_(TaskRelation.from_task.in_(task_ids), TaskRelation.to_task.in_(task_ids)),
        ),
        ("task_check", TaskCheck, TaskCheck.task_id.in_(task_ids)),
        ("task_claim", TaskClaim, TaskClaim.task_id.in_(task_ids)),
        ("unknown", Unknown, Unknown.task_id.in_(task_ids)),
        ("task_question", TaskQuestion, TaskQuestion.task_id.in_(task_ids)),
        ("checklist", Checklist, Checklist.task_id.in_(task_ids)),
        ("checklist_item", ChecklistItem, ChecklistItem.checklist_id.in_(checklist_ids_sq)),
        ("task_branch", TaskBranch, TaskBranch.task_id.in_(task_ids)),
        ("psi_document", PsiDocument, PsiDocument.story_id.in_(task_ids)),
        ("psi_run", PsiRun, PsiRun.psi_doc_id.in_(psi_doc_ids_sq)),
        ("psi_run_item", PsiRunItem, PsiRunItem.psi_run_id.in_(psi_run_ids_sq)),
        (
            "notification",
            Notification,
            sa.or_(Notification.code.in_(task_codes), Notification.code == mnemonic),
        ),
        ("app_setting", AppSetting, AppSetting.key == f"{KEY_PREFIX}:{project_id}"),
    ]


async def build_document(
    session: AsyncSession, project: Project, *, deleted_by: str, counts: dict
) -> dict:
    """Собирает документ {meta, data}: читает все срезы ОДНОЙ транзакцией
    сессии (сценарий коммитит её до записи файла)."""
    project_id, mnemonic = project.id, project.mnemonic
    ids_codes = (
        await session.execute(sa.select(Task.id, Task.code).where(Task.project_id == project_id))
    ).all()
    task_ids = [row[0] for row in ids_codes]
    task_codes = [row[1] for row in ids_codes]
    fresh_project = await session.get(Project, project_id)
    meta = {
        "formatVersion": FORMAT_VERSION,
        "project": {
            column.name: _json_value(getattr(fresh_project, column.name))
            for column in Project.__table__.columns
        },
        "deletedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "deletedBy": deleted_by,
        "counts": counts,
    }
    data = []
    for table, model, where in _slice_spec(project_id, mnemonic, task_ids, task_codes):
        # выборка ПО ТАБЛИЦЕ (не по модели): строки — словари «колонка → значение»
        # (выборка модели дала бы {имя_сущности: ORM-объект})
        rows = (await session.execute(sa.select(model.__table__).where(where))).mappings().all()
        data.append({"table": table, "rows": [_row_to_dict(row, table) for row in rows]})
    return {"meta": meta, "data": data}


def write_document(document: dict, mnemonic: str) -> str:
    """Пишет файл ЦЕЛИКОМ (tmp + os.replace), возвращает имя файла. Ошибка
    записи (каталог недоступен, файл вместо каталога) — OSError наружу:
    сценарий отвечает 500 «Не удалось сохранить экспорт — удаление отменено»
    и ничего не удаляет."""
    directory = exports_dir()
    name = export_filename(mnemonic)
    directory.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    descriptor, tmp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(payload)
        os.replace(tmp_name, directory / name)
    except BaseException:
        # частичный файл не считается экспортом — временный не оставляем
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return name
