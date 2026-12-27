"""Вложения задачи (СТ FNR-22 4.3.1): прикрепление файла или пути, версии в
хранилище конвейера вне git, наследование детьми истории, снятие версий
перед прогоном и сверка копии.

Создают и меняют вложения только люди; демон снимает версии и сверяет копию.
В БД пути — как на компьютере (мост infrastructure.paths); агентам и
проверкам отдаётся путь, видимый в контейнере."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from infrastructure.paths import expand_host, host_to_container
from repository.models import AppSetting, Chronicle, Project, Task
from repository.models.attachment import TaskAttachment, TaskAttachmentVersion
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.attachment import store
from usecase.attachment.store import AttachmentError

log = logging.getLogger("attachments")

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
ROOTS_KEY = "attachments.mount_roots"
MAX_MB_KEY = "attachments.max_version_mb"
DEFAULT_MAX_MB = 200
MIN_DESCRIPTION = 10
RULE = "ATTACH"


class AttachmentDenied(Exception):
    def __init__(self, status: int, message: str, tech: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.tech = tech


def _bad(err: AttachmentError) -> AttachmentDenied:
    return AttachmentDenied(400, err.message, err.tech)


def ensure_human(actor) -> None:
    """Агент не создаёт и не меняет вложения: иначе он мог бы подменить эталон."""
    if actor is None or getattr(actor, "user_type", None) != "human":
        raise AttachmentDenied(
            403, "Вложения создают и меняют только люди", tech="actor is not human"
        )


# ---------- настройки ----------


async def _setting(session: AsyncSession, key: str) -> str | None:
    return (
        await session.execute(sa.select(AppSetting.value).where(AppSetting.key == key))
    ).scalar_one_or_none()


async def mount_roots(session: AsyncSession) -> list[str]:
    raw = (await _setting(session, ROOTS_KEY) or "").strip()
    if raw:
        roots = json.loads(raw) if raw.startswith("[") else re.split(r"[\n,]+", raw)
        return [str(r).strip() for r in roots if str(r).strip()]
    return [os.getenv("HARNESS_HOST_HOME") or os.path.expanduser("~")]


async def max_bytes(session: AsyncSession) -> int:
    try:
        mb = int((await _setting(session, MAX_MB_KEY) or DEFAULT_MAX_MB))
    except ValueError:
        mb = DEFAULT_MAX_MB
    return max(1, mb) * 1024 * 1024


# ---------- пути ----------


def _inside(path: str, root: str) -> bool:
    root = root.rstrip("/") or "/"
    return path == root or path.startswith(root + "/") or root == "/"


async def resolve_source(session: AsyncSession, source_path: str) -> tuple[Path, str]:
    """(путь в контейнере, путь на компьютере) источника; отказ — с причиной."""
    host = os.path.normpath(str(expand_host(source_path or "")))
    roots = [os.path.normpath(str(expand_host(r))) for r in await mount_roots(session)]
    if not os.path.isabs(host) or not any(_inside(host, r) for r in roots):
        raise AttachmentDenied(
            400, "путь не виден конвейеру — загрузите файл", tech=f"вне корней {roots}"
        )
    cont = Path(host_to_container(host))
    if not cont.exists():
        if (cont.parent / f".{cont.name}.icloud").exists():
            raise AttachmentDenied(400, "файл в iCloud не скачан на устройство", tech=host)
        raise AttachmentDenied(400, "путь не виден конвейеру — загрузите файл", tech=host)
    real = cont.resolve()
    cont_roots = [Path(host_to_container(r)).resolve() for r in roots]
    if not any(_inside(str(real), str(r)) for r in cont_roots):
        raise AttachmentDenied(
            400, "путь не виден конвейеру — загрузите файл", tech=f"ссылка ведёт за корни: {real}"
        )
    return cont, host


async def _project_path(session: AsyncSession, task: Task) -> str:
    project = await session.get(Project, task.project_id)
    if project is None or not project.path:
        raise AttachmentDenied(400, "у проекта не задан путь — хранилище вложений недоступно")
    return project.path


def attachment_dir_host(project_path: str, task_code: str, name: str) -> str:
    return f"{project_path.rstrip('/')}/{store.STORE_DIR}/{task_code}/{name}"


def store_root_host(project_path: str) -> str:
    return f"{project_path.rstrip('/')}/{store.STORE_DIR}"


def _cont(path_host: str) -> Path:
    return Path(host_to_container(path_host))


# ---------- чтение ----------


async def task_by_code(session: AsyncSession, code: str) -> Task:
    task = (
        await session.execute(sa.select(Task).where(Task.code == code.upper()))
    ).scalar_one_or_none()
    if task is None:
        raise AttachmentDenied(404, f"Задача {code} не найдена")
    return task


async def _story(session: AsyncSession, task: Task) -> Task | None:
    return await session.get(Task, task.story_id) if task.story_id else None


async def _active(session: AsyncSession, task_ids: list) -> list[TaskAttachment]:
    if not task_ids:
        return []
    return list(
        (
            await session.execute(
                sa.select(TaskAttachment)
                .where(TaskAttachment.task_id.in_(task_ids), TaskAttachment.removed_at.is_(None))
                .order_by(TaskAttachment.created_at)
            )
        ).scalars()
    )


async def latest_version(session: AsyncSession, att_id) -> TaskAttachmentVersion | None:
    return (
        await session.execute(
            sa.select(TaskAttachmentVersion)
            .where(TaskAttachmentVersion.attachment_id == att_id)
            .order_by(TaskAttachmentVersion.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


@dataclass
class Visible:
    att: TaskAttachment
    owner: Task
    inherited_from: str | None
    version: TaskAttachmentVersion | None


async def visible_attachments(session: AsyncSession, task: Task) -> list[Visible]:
    """Свои вложения и унаследованные от истории (только чтение)."""
    story = await _story(session, task)
    out: list[Visible] = []
    for att in await _active(session, [task.id]):
        out.append(Visible(att, task, None, await latest_version(session, att.id)))
    if story is not None:
        for att in await _active(session, [story.id]):
            out.append(Visible(att, story, story.code, await latest_version(session, att.id)))
    return out


async def find_visible(session: AsyncSession, task: Task, name: str) -> Visible:
    for v in await visible_attachments(session, task):
        if v.att.name == name:
            return v
    raise AttachmentDenied(404, f"Вложение {name} не найдено")


async def _own(session: AsyncSession, task: Task, name: str) -> TaskAttachment:
    for v in await visible_attachments(session, task):
        if v.att.name == name:
            if v.inherited_from:
                raise AttachmentDenied(
                    403, f"Вложение {name} унаследовано из истории {v.inherited_from}"
                )
            return v.att
    raise AttachmentDenied(404, f"Вложение {name} не найдено")


def version_dir_cont(v: TaskAttachmentVersion) -> Path:
    return _cont(v.stored_path)


def _manifest(v: TaskAttachmentVersion | None) -> dict | None:
    if v is None:
        return None
    vdir = version_dir_cont(v)
    return store.read_manifest(vdir.parent, v.version)


def describe(v: Visible) -> dict:
    att, ver = v.att, v.version
    manifest = _manifest(ver) or {}
    per_file = manifest.get("readability") or {}
    files = sorted(manifest.get("files") or {})
    source_ok = True
    if att.source_kind == "path" and att.source_path:
        source_ok = _cont(att.source_path).exists()
    return {
        "name": att.name,
        "description": att.description,
        "sourceKind": att.source_kind,
        "sourcePath": att.source_path,
        "includeMask": store.parse_mask(att.include_mask),
        "isReference": att.is_reference,
        "readability": att.readability,
        "readabilityCounts": store.readability_counts(per_file),
        "isFolder": bool(manifest.get("folder")),
        "files": files[:500],
        "derived": sorted(manifest.get("derived") or {})[:200],
        "version": ver.version if ver else None,
        "versionAt": ver.created_at.isoformat() if ver and ver.created_at else None,
        "sizeBytes": ver.size_bytes if ver else None,
        "storedPath": str(version_dir_cont(ver)) if ver else None,
        "inheritedFrom": v.inherited_from,
        "sourceAvailable": source_ok,
        "warning": None
        if source_ok or ver is None
        else f"источник недоступен — работа идёт по версии {ver.version}",
    }


async def list_attachments(session: AsyncSession, task: Task) -> list[dict]:
    return [describe(v) for v in await visible_attachments(session, task)]


# ---------- версии ----------


def _lock_key(att_id) -> int:
    return int.from_bytes(hashlib.sha256(str(att_id).encode()).digest()[:8], "big", signed=True)


async def _new_version(
    session: AsyncSession,
    att: TaskAttachment,
    owner: Task,
    project_path: str,
    entries: list[tuple[str, Path]],
    scan: store.Scan,
    folder: bool = False,
) -> tuple[TaskAttachmentVersion, dict]:
    """Копия-версия под замком вложения (демон и API — разные процессы)."""
    await session.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(att.id)})
    current = (
        await session.execute(
            sa.select(sa.func.max(TaskAttachmentVersion.version)).where(
                TaskAttachmentVersion.attachment_id == att.id
            )
        )
    ).scalar_one()
    number = int(current or 0) + 1
    dir_host = attachment_dir_host(project_path, owner.code, att.name)
    store.ensure_git_exclude(_cont(project_path))
    manifest = await asyncio.to_thread(
        store.build_version, _cont(dir_host), number, entries, scan, folder
    )
    row = TaskAttachmentVersion(
        id=uuid.uuid4(),
        attachment_id=att.id,
        version=number,
        fingerprint=scan.fingerprint,
        stored_path=f"{dir_host}/v{number}",
        size_bytes=scan.total_size,
    )
    session.add(row)
    att.readability = store.overall_readability(manifest.get("readability") or {})
    await session.flush()
    return row, manifest


def _chronicle(task_id, message: str, actor=None) -> Chronicle:
    if actor is not None:
        return Chronicle(
            task_id=task_id,
            event_type="field",
            author_id=actor.id,
            author_kind="human",
            message=message,
        )
    return Chronicle(
        task_id=task_id, event_type="agent", author_kind="auto", rule_code=RULE, message=message
    )


def _validate(name: str, description: str) -> None:
    if not NAME_RE.match(name or ""):
        raise AttachmentDenied(
            400, "имя вложения: латиница, цифры и дефис, до 64 знаков", tech=f"name={name!r}"
        )
    if len((description or "").strip()) < MIN_DESCRIPTION:
        raise AttachmentDenied(400, "описание вложения — не короче 10 символов: что это и зачем")


async def _name_taken_in_story(session: AsyncSession, task: Task, name: str) -> bool:
    """Имя уникально в пределах истории и её детей (СТ 4.3.1 п.2, п.6)."""
    ids: list = []
    if task.story_id:
        ids.append(task.story_id)
    ids += list(
        (await session.execute(sa.select(Task.id).where(Task.story_id == task.id))).scalars()
    )
    if not ids:
        return False
    return bool(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskAttachment)
                .where(
                    TaskAttachment.task_id.in_(ids),
                    TaskAttachment.name == name,
                    TaskAttachment.removed_at.is_(None),
                )
            )
        ).scalar_one()
    )


async def _prepare_row(
    session: AsyncSession, actor, task: Task, name: str, description: str, **fields
) -> TaskAttachment:
    _validate(name, description)
    existing = (
        await session.execute(
            sa.select(TaskAttachment).where(
                TaskAttachment.task_id == task.id, TaskAttachment.name == name
            )
        )
    ).scalar_one_or_none()
    if existing is not None and existing.removed_at is None:
        raise AttachmentDenied(400, "имя занято в истории", tech=f"{task.code}: {name}")
    if await _name_taken_in_story(session, task, name):
        raise AttachmentDenied(400, "имя занято в истории", tech=f"история/дети {task.code}")
    if existing is not None:  # убранное ранее имя: версии продолжаются
        existing.removed_at = None
        existing.description = description.strip()
        for key, value in fields.items():
            setattr(existing, key, value)
        return existing
    att = TaskAttachment(
        id=uuid.uuid4(),
        task_id=task.id,
        name=name,
        description=description.strip(),
        created_by=actor.id,
        readability="none",
        **fields,
    )
    session.add(att)
    await session.flush()
    return att


async def attach_path(
    session: AsyncSession,
    actor,
    task: Task,
    *,
    name: str,
    description: str,
    source_path: str,
    include_mask: list[str] | None = None,
    is_reference: bool = False,
) -> dict:
    ensure_human(actor)
    project_path = await _project_path(session, task)
    cont, host = await resolve_source(session, source_path)
    mask = store.parse_mask(include_mask) if cont.is_dir() else None
    limit = await max_bytes(session)
    try:
        entries, scan = await asyncio.to_thread(store.scan_source, cont, mask, limit, None)
    except AttachmentError as err:
        raise _bad(err) from err
    if not entries:
        raise AttachmentDenied(400, "по маске не найдено ни одного файла", tech=str(mask))
    att = await _prepare_row(
        session,
        actor,
        task,
        name,
        description,
        source_kind="path",
        source_path=host,
        include_mask=json.dumps(mask, ensure_ascii=False) if mask else None,
        is_reference=bool(is_reference),
    )
    ver, _ = await _new_version(session, att, task, project_path, entries, scan, cont.is_dir())
    session.add(
        _chronicle(
            task.id,
            f"Вложение {name} прикреплено: путь {host}, v{ver.version}"
            + (" (эталон)" if att.is_reference else ""),
            actor,
        )
    )
    await session.commit()
    return describe(Visible(att, task, None, ver))


@dataclass(frozen=True)
class Upload:
    """Загруженный файл: имя от пользователя и временный файл на диске."""

    filename: str
    path: Path


async def spool_upload(filename: str, read, limit: int, size_hint: int | None = None) -> Upload:
    """Загрузка кусками во временный файл с подсчётом: целиком в память не
    читается; больше предела — отказ без дочитывания. Удаляет вызывающий."""
    if size_hint is not None and size_hint > limit:
        raise AttachmentDenied(400, "превышен размер", tech=f"{size_hint} > {limit}")
    fd, tmp = tempfile.mkstemp(prefix="att-upload-")
    total = 0
    try:
        with os.fdopen(fd, "wb") as fh:
            while chunk := await read(1 << 20):
                total += len(chunk)
                if total > limit:
                    raise AttachmentDenied(400, "превышен размер", tech=f"> {limit}")
                fh.write(chunk)
    except BaseException:
        os.unlink(tmp)
        raise
    return Upload(filename, Path(tmp))


async def _upload_version(
    session: AsyncSession, att: TaskAttachment, task: Task, upload: Upload
) -> TaskAttachmentVersion:
    project_path = await _project_path(session, task)
    limit = await max_bytes(session)
    size = upload.path.stat().st_size
    if size > limit:
        raise AttachmentDenied(400, "превышен размер", tech=f"{size} > {limit}")
    entries = [(store.safe_name(upload.filename), upload.path)]
    try:
        scan = await asyncio.to_thread(store.scan_entries, entries, limit, None)
    except AttachmentError as err:
        raise _bad(err) from err
    ver, _ = await _new_version(session, att, task, project_path, entries, scan)
    return ver


async def attach_upload(
    session: AsyncSession,
    actor,
    task: Task,
    *,
    name: str,
    description: str,
    filename: str,
    data: bytes | None = None,
    upload: Upload | None = None,
    is_reference: bool = False,
) -> dict:
    """upload — файл, уже сохранённый кусками (API); data — байты (внутренние вызовы)."""
    ensure_human(actor)
    await _project_path(session, task)
    if upload is None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "upload"
            path.write_bytes(data or b"")
            return await attach_upload(
                session,
                actor,
                task,
                name=name,
                description=description,
                filename=filename,
                upload=Upload(filename, path),
                is_reference=is_reference,
            )
    att = await _prepare_row(
        session,
        actor,
        task,
        name,
        description,
        source_kind="upload",
        source_path=None,
        include_mask=None,
        is_reference=bool(is_reference),
    )
    ver = await _upload_version(session, att, task, upload)
    session.add(
        _chronicle(
            task.id,
            f"Вложение {name} прикреплено: файл {store.safe_name(filename)}, v{ver.version}"
            + (" (эталон)" if att.is_reference else ""),
            actor,
        )
    )
    await session.commit()
    return describe(Visible(att, task, None, ver))


async def patch_attachment(
    session: AsyncSession, actor, task: Task, name: str, fields: dict
) -> dict:
    ensure_human(actor)
    att = await _own(session, task, name)
    notes: list[str] = []
    if "description" in fields and fields["description"] is not None:
        _validate(att.name, fields["description"])
        att.description = str(fields["description"]).strip()
        notes.append("описание")
    if "is_reference" in fields and fields["is_reference"] is not None:
        att.is_reference = bool(fields["is_reference"])
        notes.append("эталон: " + ("да" if att.is_reference else "нет"))
    if "include_mask" in fields:
        if att.source_kind != "path":
            raise AttachmentDenied(400, "маска есть только у вложения-пути")
        mask = store.parse_mask(fields["include_mask"])
        att.include_mask = json.dumps(mask, ensure_ascii=False) if mask else None
        notes.append("маска")
    if not notes:
        raise AttachmentDenied(400, "нечего менять")
    session.add(_chronicle(task.id, f"Вложение {name} изменено: {', '.join(notes)}", actor))
    await session.flush()
    if "include_mask" in fields:  # другая маска — другое содержимое: версия сразу
        from usecase.attachment.refresh import snapshot

        await snapshot(session, att, task, actor=actor, strict=True)
    await session.commit()
    return describe(Visible(att, task, None, await latest_version(session, att.id)))


async def refresh_attachment(
    session: AsyncSession,
    actor,
    task: Task,
    name: str,
    upload: Upload | None = None,
) -> dict:
    ensure_human(actor)
    att = await _own(session, task, name)
    if att.source_kind == "upload":
        if upload is None:
            raise AttachmentDenied(400, "для загруженного вложения приложите новый файл")
        before = await latest_version(session, att.id)
        ver = await _upload_version(session, att, task, upload)
        session.add(
            _chronicle(
                task.id,
                f"Вложение {name} обновлено: v{before.version if before else 0} → v{ver.version}, "
                f"файл заменён ({store.safe_name(upload.filename)})",
                actor,
            )
        )
    else:
        if upload is not None:
            raise AttachmentDenied(400, "нужен ровно один источник: файл или путь")
        from usecase.attachment.refresh import snapshot

        await snapshot(session, att, task, actor=actor, strict=True)
    await session.commit()
    return describe(Visible(att, task, None, await latest_version(session, att.id)))


async def remove_attachment(session: AsyncSession, actor, task: Task, name: str) -> None:
    ensure_human(actor)
    att = await _own(session, task, name)
    att.removed_at = sa.func.now()
    session.add(_chronicle(task.id, f"Вложение {name} убрано (версии сохранены)", actor))
    await session.commit()


# ---------- удаление вместе с проектом/задачей (FNR-17) ----------


def remove_project_store(project_path: str | None) -> None:
    if project_path:
        store.remove_tree(_cont(store_root_host(project_path)))


def remove_task_store(project_path: str | None, task_code: str) -> None:
    if project_path:
        store.remove_tree(_cont(f"{store_root_host(project_path)}/{task_code}"))
