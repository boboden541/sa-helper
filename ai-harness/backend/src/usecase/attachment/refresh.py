"""Снятие версий вложений и сверка копии в хранилище (СТ FNR-22 4.3.1 пп.5, 9, 12):
перед прогоном агента по задаче или её детям и перед визуальной сверкой."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field

import sqlalchemy as sa
from repository.models import Chronicle, Task, Unknown
from repository.models.attachment import TaskAttachment
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.attachment import store
from usecase.attachment.service import (
    AttachmentDenied,
    Visible,
    _bad,
    _chronicle,
    _manifest,
    _new_version,
    _project_path,
    _setting,
    latest_version,
    max_bytes,
    resolve_source,
    version_dir_cont,
    visible_attachments,
)
from usecase.attachment.store import AttachmentError

log = logging.getLogger("attachments")
TIMEOUT_KEY = "attachments.refresh_timeout_sec"
DEFAULT_TIMEOUT = 60.0


@dataclass
class SnapshotResult:
    changed: bool = False
    warning: str | None = None


async def snapshot(
    session: AsyncSession, att: TaskAttachment, owner: Task, actor=None, strict: bool = False
) -> SnapshotResult:
    """Новая версия вложения-пути, если источник изменился. Источник
    недоступен: strict — отказ, иначе работа по последней версии с
    предупреждением (СТ 4.3.1 п.12)."""
    if att.source_kind != "path" or not att.source_path:
        return SnapshotResult()
    project_path = await _project_path(session, owner)
    last = await latest_version(session, att.id)
    last_manifest = _manifest(last)
    limit = await max_bytes(session)
    try:
        cont, _host = await resolve_source(session, att.source_path)
        entries, scan = await asyncio.to_thread(
            store.scan_source,
            cont,
            store.parse_mask(att.include_mask),
            limit,
            (last_manifest or {}).get("files"),
        )
    except (AttachmentDenied, AttachmentError) as err:
        if strict or last is None:
            raise err if isinstance(err, AttachmentDenied) else _bad(err)
        return SnapshotResult(
            warning=f"Вложение {att.name}: источник недоступен ({err.message}) — "
            f"работа идёт по версии v{last.version}"
        )
    if last is not None and scan.fingerprint == last.fingerprint:
        return SnapshotResult()
    ver, manifest = await _new_version(
        session, att, owner, project_path, entries, scan, cont.is_dir()
    )
    changed = store.changed_files((last_manifest or {}).get("files"), manifest["files"])
    listing = ", ".join(changed[:15]) + (f" и ещё {len(changed) - 15}" if len(changed) > 15 else "")
    session.add(
        _chronicle(
            owner.id,
            f"Вложение {att.name} обновлено: v{last.version if last else 0} → v{ver.version}, "
            f"изменённые файлы: {listing or '—'}",
            actor,
        )
    )
    return SnapshotResult(changed=True)


@dataclass
class RefreshResult:
    warnings: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    tampered: list[dict] = field(default_factory=list)  # {name, version, files, repaired}

    @property
    def problems(self) -> list[str]:
        return [
            f"вложение {t['name']} изменено в обход (v{t['version']})"
            for t in self.tampered
            if not t["repaired"]
        ]


async def _chronicle_once(session: AsyncSession, task_id, message: str, since) -> None:
    """Предупреждение о недоступном источнике — один раз на версию."""
    q = (
        sa.select(sa.func.count())
        .select_from(Chronicle)
        .where(Chronicle.task_id == task_id, Chronicle.message == message)
    )
    if since is not None:
        q = q.where(Chronicle.created_at >= since)
    if not (await session.execute(q)).scalar_one():
        session.add(_chronicle(task_id, message))


async def _record_tamper(
    session: AsyncSession, task: Task, att: TaskAttachment, version: int, files, repaired: bool
) -> None:
    question = (
        f"вложение {att.name} изменено в обход (v{version}): "
        + ", ".join(files[:10])
        + (f" и ещё {len(files) - 10}" if len(files) > 10 else "")
    )
    qhash = hashlib.sha256(f"attachment-tamper:{att.id}:v{version}".encode()).hexdigest()
    row = (
        await session.execute(
            sa.select(Unknown).where(Unknown.task_id == task.id, Unknown.question_hash == qhash)
        )
    ).scalar_one_or_none()
    status = "resolved" if repaired else "open"
    resolution = "копия восстановлена демоном из источника" if repaired else None
    if row is None:
        session.add(
            Unknown(
                task_id=task.id,
                question=question,
                question_hash=qhash,
                severity="high",
                status=status,
                resolution=resolution,
            )
        )
    elif not repaired or row.status != "resolved":
        row.status, row.resolution, row.question = status, resolution, question


async def _verify(
    session: AsyncSession, task: Task, v: Visible, result: RefreshResult, strict: bool = False
) -> None:
    ver = await latest_version(session, v.att.id)
    if ver is None:
        return
    vdir = version_dir_cont(ver)
    bad = await asyncio.to_thread(store.verify_version, vdir.parent, ver.version, strict)
    if not bad:
        return
    repaired = False
    if v.att.source_kind == "path" and v.att.source_path:
        try:
            cont, _ = await resolve_source(session, v.att.source_path)
            entries, scan = await asyncio.to_thread(
                store.scan_source,
                cont,
                store.parse_mask(v.att.include_mask),
                await max_bytes(session),
                None,
            )
            if scan.fingerprint == ver.fingerprint:
                await asyncio.to_thread(
                    store.build_version, vdir.parent, ver.version, entries, scan, cont.is_dir()
                )
                repaired = True
        except (AttachmentDenied, AttachmentError):
            repaired = False
    await _record_tamper(session, task, v.att, ver.version, bad, repaired)
    tail = (
        "копия восстановлена из источника"
        if repaired
        else "восстановить нечем — неизвестность открыта"
    )
    session.add(
        _chronicle(
            v.owner.id,
            f"Вложение {v.att.name} v{ver.version} изменено в обход: "
            f"{', '.join(bad[:10])} — {tail}",
        )
    )
    result.tampered.append(
        {"name": v.att.name, "version": ver.version, "files": bad, "repaired": repaired}
    )


async def refresh_for_task(
    session: AsyncSession, task: Task, strict: bool = False
) -> RefreshResult:
    """Перед прогоном агента и перед визуальной сверкой (СТ 4.3.1 пп.5, 9):
    новые версии изменившихся источников (своих и истории) и сверка копий
    (strict — по sha каждого файла). Коммитит сам."""
    result = RefreshResult()
    for v in await visible_attachments(session, task):
        try:
            snap = await snapshot(session, v.att, v.owner)
        except (AttachmentDenied, AttachmentError) as err:
            result.warnings.append(f"Вложение {v.att.name}: {err.message}")
            continue
        if snap.changed:
            result.updated.append(v.att.name)
        if snap.warning:
            result.warnings.append(snap.warning)
            last = await latest_version(session, v.att.id)
            await _chronicle_once(
                session, v.owner.id, snap.warning, last.created_at if last else None
            )
        await _verify(session, task, v, result, strict)
    await session.commit()
    return result


async def refresh_timeout(session: AsyncSession) -> float:
    raw = await _setting(session, TIMEOUT_KEY)
    try:
        return max(1.0, float(raw)) if raw else DEFAULT_TIMEOUT
    except ValueError:
        return DEFAULT_TIMEOUT


async def refresh_for_run(maker, task_id) -> RefreshResult | None:
    """Точка вызова демона перед прогоном: своя транзакция и предел времени
    (attachments.refresh_timeout_sec); сбой и таймаут не роняют запуск —
    работа идёт по последней снятой версии."""
    try:
        async with maker() as session:
            task = await session.get(Task, task_id)
            if task is None:
                return None
            limit = await refresh_timeout(session)
            return await asyncio.wait_for(refresh_for_task(session, task), timeout=limit)
    except Exception:  # noqa: BLE001 — вложения не должны срывать прогон (и таймаут)
        log.warning("attachments refresh failed for %s", task_id, exc_info=True)
        return None


async def prepare_for_check(session: AsyncSession, task: Task):
    """Перед визуальной сверкой (4.3.2): снять версии, сверить копии; вернуть
    (вложения по имени, проблемы — копия изменена в обход и не восстановлена)."""
    from usecase.attachment.refs import current_attachment_refs

    result = await refresh_for_task(session, task, strict=True)
    return await current_attachment_refs(session, task), result.problems
