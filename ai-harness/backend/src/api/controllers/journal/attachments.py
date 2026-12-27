"""Вложения задачи (СТ FNR-22 4.3.1 п.2): файлы и пути на устройстве вне git.

Создают и меняют вложения только люди: запрос агента — 403 (агент мог бы
подменить эталон). Читать могут все: список, версии, просмотр файла."""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, Response
from repository.models import User
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile
from usecase.attachment import service as att
from usecase.attachment import store

from api.deps import get_actor, get_session
from api.middleware.errors import ApiError

router = APIRouter()

MAX_JSON = 64 * 1024
WRITE_HEADER = "x-harness-request"
MULTIPART_OVERHEAD = 1024 * 1024  # поля формы и границы multipart сверх файла
# текстовые типы отдаются как text/plain: HTML/SVG вложения не исполняются в origin трекера
_TEXT_AS_PLAIN = store.TEXT_EXT
_INLINE = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "pdf": "application/pdf",
}


def _api(err: att.AttachmentDenied) -> ApiError:
    return ApiError(err.status, err.message, tech=err.tech)


def _guard_write(request: Request, actor: User | None) -> None:
    """Изменяющий запрос вложений — только от человека из интерфейса трекера.

    Агент: пользователь-агент или запрос из контейнера агентов (live_guard) —
    независимо от включателя HARNESS_LIVE_GUARD. Межсайтовый запрос: без
    своего заголовка X-Harness-Request (браузер не пошлёт его с чужой страницы
    без preflight) и без Sec-Fetch-Site: same-origin — отказ; иначе при
    auth.required=false чужая страница прикрепила бы, например, ~/.ssh."""
    from api.middleware.live_guard import agent_addresses

    client = request.client.host if request.client else None
    if client and client in agent_addresses():
        raise ApiError(403, "Вложения создают и меняют только люди", tech=f"agent zone: {client}")
    if (
        request.headers.get(WRITE_HEADER) != "1"
        and request.headers.get("sec-fetch-site") != "same-origin"
    ):
        raise ApiError(
            403,
            "Запрос отклонён: вложения меняются только из интерфейса трекера",
            tech=f"нет {WRITE_HEADER}: 1 и Sec-Fetch-Site: same-origin",
        )
    try:
        att.ensure_human(actor)
    except att.AttachmentDenied as err:
        raise _api(err) from err


def _mask(value) -> list[str] | None:
    if value in (None, ""):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip().startswith("[") else value.split(",")
        except ValueError as err:
            raise ApiError(400, "маска — список шаблонов путей") from err
    if not isinstance(value, list):
        raise ApiError(400, "маска — список шаблонов путей")
    return [str(v).strip() for v in value if str(v).strip()]


def _bool(value) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _drop(upload: att.Upload | None) -> None:
    if upload is not None:
        upload.path.unlink(missing_ok=True)


async def _body(request: Request, session: AsyncSession) -> tuple[dict, att.Upload | None]:
    """JSON (только application/json) или multipart (поле file). Файл
    пишется кусками во временный файл с подсчётом; удаляет вызывающий (_drop)."""
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype == "multipart/form-data":
        limit = await att.max_bytes(session)
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > limit + MULTIPART_OVERHEAD:
            raise ApiError(400, "превышен размер", tech=f"Content-Length {length} > {limit}")
        form = await request.form()
        data: dict = {}
        upload: att.Upload | None = None
        try:
            for key, value in form.multi_items():
                if isinstance(value, UploadFile):
                    if upload is not None:
                        raise ApiError(400, "нужен ровно один источник: файл или путь")
                    upload = await att.spool_upload(
                        value.filename or "file", value.read, limit, value.size
                    )
                else:
                    data[key] = value
        except att.AttachmentDenied as err:
            _drop(upload)
            raise _api(err) from err
        except BaseException:
            _drop(upload)
            raise
        finally:
            await form.close()
        return data, upload
    raw = await request.body()
    if not raw.strip():
        return {}, None
    if ctype != "application/json":
        raise ApiError(415, "тело запроса — application/json или multipart/form-data")
    if len(raw) > MAX_JSON:
        raise ApiError(400, "слишком большой запрос")
    try:
        data = json.loads(raw)
    except ValueError as err:
        raise ApiError(400, "тело запроса — JSON") from err
    if not isinstance(data, dict):
        raise ApiError(400, "тело запроса — JSON-объект")
    return data, None


def _pick(data: dict, *keys):
    for k in keys:
        if k in data:
            return data[k]
    return None


@router.get("/tasks/{code}/attachments")
async def attachments_list(
    code: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    try:
        task = await att.task_by_code(session, code)
        return {"items": await att.list_attachments(session, task)}
    except att.AttachmentDenied as err:
        raise _api(err) from err


@router.post("/tasks/{code}/attachments", status_code=201)
async def attachments_add(
    code: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    _guard_write(request, actor)
    data, upload = await _body(request, session)
    try:
        name = str(data.get("name") or "").strip()
        description = str(data.get("description") or "")
        source_path = str(_pick(data, "source_path", "sourcePath") or "").strip()
        is_ref = _bool(_pick(data, "is_reference", "isReference") or False)
        if bool(source_path) == bool(upload):
            raise ApiError(400, "нужен ровно один источник: файл или путь")
        task = await att.task_by_code(session, code)
        if upload is not None:
            return await att.attach_upload(
                session,
                actor,
                task,
                name=name,
                description=description,
                filename=upload.filename,
                upload=upload,
                is_reference=is_ref,
            )
        return await att.attach_path(
            session,
            actor,
            task,
            name=name,
            description=description,
            source_path=source_path,
            include_mask=_mask(_pick(data, "include_mask", "includeMask")),
            is_reference=is_ref,
        )
    except att.AttachmentDenied as err:
        await session.rollback()
        raise _api(err) from err
    finally:
        _drop(upload)


@router.patch("/tasks/{code}/attachments/{name}")
async def attachments_patch(
    code: str,
    name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    _guard_write(request, actor)
    data, upload = await _body(request, session)
    _drop(upload)
    fields: dict = {}
    if "description" in data:
        fields["description"] = data["description"]
    ref = _pick(data, "is_reference", "isReference")
    if ref is not None:
        fields["is_reference"] = _bool(ref)
    if "include_mask" in data or "includeMask" in data:
        fields["include_mask"] = _mask(_pick(data, "include_mask", "includeMask"))
    try:
        task = await att.task_by_code(session, code)
        return await att.patch_attachment(session, actor, task, name, fields)
    except att.AttachmentDenied as err:
        await session.rollback()
        raise _api(err) from err


@router.post("/tasks/{code}/attachments/{name}/refresh")
async def attachments_refresh(
    code: str,
    name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    _guard_write(request, actor)
    _data, upload = await _body(request, session)
    try:
        task = await att.task_by_code(session, code)
        return await att.refresh_attachment(session, actor, task, name, upload)
    except att.AttachmentDenied as err:
        await session.rollback()
        raise _api(err) from err
    finally:
        _drop(upload)


@router.delete("/tasks/{code}/attachments/{name}", status_code=204)
async def attachments_remove(
    code: str,
    name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    _guard_write(request, actor)
    try:
        task = await att.task_by_code(session, code)
        await att.remove_attachment(session, actor, task, name)
    except att.AttachmentDenied as err:
        await session.rollback()
        raise _api(err) from err
    return Response(status_code=204)


@router.get("/tasks/{code}/attachments/{name}/versions/{version}/file")
async def attachments_file(
    code: str,
    name: str,
    version: int,
    path: str | None = None,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Файл версии (path — файл внутри папки); папка без path — список файлов."""
    import sqlalchemy as sa
    from repository.models.attachment import TaskAttachmentVersion

    try:
        task = await att.task_by_code(session, code)
        visible = await att.find_visible(session, task, name)
    except att.AttachmentDenied as err:
        raise _api(err) from err
    ver = (
        await session.execute(
            sa.select(TaskAttachmentVersion).where(
                TaskAttachmentVersion.attachment_id == visible.att.id,
                TaskAttachmentVersion.version == version,
            )
        )
    ).scalar_one_or_none()
    if ver is None:
        raise ApiError(404, f"Версия v{version} вложения {name} не найдена")
    vdir = att.version_dir_cont(ver).resolve()
    manifest = store.read_manifest(vdir.parent, version) or {}
    files = sorted(manifest.get("files") or {})
    derived = sorted(manifest.get("derived") or {})
    if not path:
        if manifest.get("folder") or len(files) != 1:
            per_file = manifest.get("readability") or {}
            return {
                "files": [
                    {
                        "path": f,
                        "size": manifest["files"][f]["size"],
                        "readability": per_file.get(f),
                    }
                    for f in files
                ],
                "derived": derived,
            }
        path = files[0]
    target = (vdir / path).resolve()
    if vdir not in target.parents or not target.is_file():
        raise ApiError(404, "Файл не найден в версии вложения")
    return _file_response(target)


def _file_response(target: Path) -> FileResponse:
    ext = target.suffix.lower().lstrip(".")
    headers = {"X-Content-Type-Options": "nosniff"}
    if ext != "pdf":  # встроенный просмотрщик PDF не работает в песочнице
        headers["Content-Security-Policy"] = "sandbox"
    if ext in _INLINE:
        media, disposition = _INLINE[ext], "inline"
    elif ext in _TEXT_AS_PLAIN or ext in ("md", "csv"):
        media, disposition = "text/plain; charset=utf-8", "inline"
    else:
        media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        disposition = "attachment"
    return FileResponse(
        target,
        media_type=media,
        headers=headers,
        filename=target.name,
        content_disposition_type=disposition,
    )


@router.post("/attachments/check")
async def attachments_check(
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Проверка пути до прикрепления (диалог создания задачи: ошибка видна сразу,
    задача ещё не создана). Ничего не записывает."""
    import asyncio

    _guard_write(request, actor)
    data, upload = await _body(request, session)
    _drop(upload)
    try:
        cont, host = await att.resolve_source(
            session, str(_pick(data, "source_path", "sourcePath") or "")
        )
        mask = _mask(_pick(data, "include_mask", "includeMask")) if cont.is_dir() else None
        entries, scan = await asyncio.to_thread(
            store.scan_source, cont, mask, await att.max_bytes(session), None
        )
    except att.AttachmentDenied as err:
        raise _api(err) from err
    except store.AttachmentError as err:
        raise ApiError(400, err.message, tech=err.tech) from err
    if not entries:
        raise ApiError(400, "по маске не найдено ни одного файла")
    per_file = {rel: store.readability_of(rel) for rel, _ in entries}
    return {
        "ok": True,
        "path": host,
        "isFolder": cont.is_dir(),
        "files": len(entries),
        "sizeBytes": scan.total_size,
        "readability": store.overall_readability(per_file),
        "readabilityCounts": store.readability_counts(per_file),
    }
