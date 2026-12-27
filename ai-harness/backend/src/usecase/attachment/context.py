"""Блок «Вложения» в контексте агента (СТ FNR-22 4.3.1 п.7): имя, описание,
версия, путь к копии в хранилище, читаемость, отметка «эталон». Содержимое не
кладётся — агент открывает нужное сам; оригинал на устройстве не показывается."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from usecase.attachment import store
from usecase.attachment.service import _manifest, version_dir_cont, visible_attachments

_READ = {"full": "агенты прочтут", "partial": "частично", "none": "не прочтут"}


async def attachments_block(session: AsyncSession, task) -> str | None:
    items = [v for v in await visible_attachments(session, task) if v.version is not None]
    if not items:
        return None
    lines = [
        "\n## Вложения",
        "Материалы задачи — копии-версии в хранилище конвейера (вне git). Только чтение: "
        "менять копию, хранилище и сами вложения нельзя. Содержимое в контекст не вложено — "
        "открывай нужное по пути. Рядом с .docx/.xlsx лежит текстовое представление "
        "(.md, .csv по листам).",
    ]
    for v in items:
        att, ver = v.att, v.version
        manifest = _manifest(ver) or {}
        files = sorted(manifest.get("files") or {})
        path = version_dir_cont(ver)
        if manifest.get("folder"):
            counts = store.readability_counts(manifest.get("readability") or {})
            kind = (
                f"папка, {len(files)} файлов (агенты прочтут {counts['full']}, "
                f"частично {counts['partial']}, не прочтут {counts['none']})"
            )
            where = f"{path}/"
        else:
            kind = f"файл, {_READ.get(att.readability, att.readability)}"
            where = str(path / files[0]) if files else f"{path}/"
        marks = " · ЭТАЛОН" if att.is_reference else ""
        origin = f" · из истории {v.inherited_from}" if v.inherited_from else ""
        lines.append(
            f"- **{att.name}**{marks} — {att.description} · v{ver.version} · {kind} · "
            f"путь: `{where}`{origin}"
        )
    return "\n".join(lines)
