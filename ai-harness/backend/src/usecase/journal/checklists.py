"""Чеклисты карточки: текстовый формат `- ~ x + !` и `#`–`#####` (ФТ-ah-9, B3).

Парсер и перезапись элементов перенесены из контроллера journal (расщепление B2);
контроллер только проверяет kind, находит задачу и возвращает ответ.
"""

from __future__ import annotations

from repository.models import Task, User
from sqlalchemy.ext.asyncio import AsyncSession

STATUS_BY_MARK = {"-": "todo", "~": "in_progress", "x": "closed", "+": "done", "!": "failed"}


def parse_lines(lines: str) -> list[dict]:
    """Текст → список элементов: `#`–`#####` заголовки, `метка текст` пункты."""
    import re

    out: list[dict] = []
    for raw in lines.splitlines():
        line = raw.strip()
        if not line:
            continue
        heading = re.match(r"^(#{1,5})\s+(.*)$", line)
        if heading:
            out.append(
                {
                    "kind": "heading",
                    "level": len(heading.group(1)),
                    "text": heading.group(2),
                    "status": None,
                }
            )
        else:
            item = re.match(r"^([~+x!\-])\s+(.*)$", line)
            status = STATUS_BY_MARK.get(item.group(1), "todo") if item else "todo"
            text = item.group(2) if item else line
            out.append({"kind": "item", "level": None, "text": text, "status": status})
    return out


async def put_checklist(
    session: AsyncSession, actor: User, task: Task, kind: str, lines: str
) -> int:
    """Перезаписывает элементы чеклиста `kind` из текста; пишет событие в хронику.
    Возвращает число занятых строк (позиция последнего элемента + 1)."""
    import sqlalchemy as sa
    from repository.models import Checklist, ChecklistItem, Chronicle

    chk = (
        await session.execute(
            sa.select(Checklist).where(Checklist.task_id == task.id, Checklist.kind == kind)
        )
    ).scalar_one_or_none()
    if chk is None:
        chk = Checklist(task_id=task.id, kind=kind)
        session.add(chk)
        await session.flush()
    await session.execute(sa.delete(ChecklistItem).where(ChecklistItem.checklist_id == chk.id))

    position = 0
    for element in parse_lines(lines):
        if element["kind"] == "heading":
            session.add(
                ChecklistItem(
                    checklist_id=chk.id,
                    position=position,
                    kind="heading",
                    level=element["level"],
                    text=element["text"],
                )
            )
        else:
            session.add(
                ChecklistItem(
                    checklist_id=chk.id,
                    position=position,
                    kind="item",
                    text=element["text"],
                    status=element["status"],
                )
            )
        position += 1
    # пересмотр плана = заверка текущей версией эталона. Исключение — psi:
    # его заверяет ТОЛЬКО регистрация версии документа (create_version),
    # иначе PUT старых строк маскировал бы дрейф (ночь VITRINA-1, 02.11)
    if kind != "psi":
        chk.source_ref_version = task.ref_version
    session.add(
        Chronicle(
            task_id=task.id,
            event_type="field",
            author_id=actor.id,
            author_kind="agent" if actor.user_type == "agent" else "human",
            message=f"Чеклист {kind} обновлён ({position} строк)",
        )
    )
    await session.commit()
    return position


_SYNC_STATUS_MAP = {
    "todo": "todo",
    "pending": "todo",
    "open": "todo",
    "in_progress": "in_progress",
    "active": "in_progress",
    "done": "done",
    "completed": "done",
    "closed": "closed",
    "failed": "failed",
    "blocked": "failed",
}


def _norm_sync_status(raw: str | None) -> str:
    return _SYNC_STATUS_MAP.get(str(raw or "todo").strip().lower(), "todo")


async def sync_checklist_items(
    session: AsyncSession,
    task: Task,
    kind: str,
    *,
    mode: str = "set",
    items: list[dict] | None = None,
) -> dict:
    """Живое обновление чеклиста агентом (FNR-21 FR-1.3: mcp__harness__checklist_sync
    и мост TodoWrite). Пишет напрямую в БД без ожидания конца прогона.
    mode:
      - 'set': задать/перезаписать план шагов (список {text, status?, kind?, level?})
      - 'append': добавить новые пункты в конец (идемпотентно по text)
      - 'update': обновить статус/текст по position (или совпадению text),
        отсутствующие пункты с непустым text дописываются в конец.
    """
    import sqlalchemy as sa
    from repository.models import Checklist, ChecklistItem

    if kind not in ("developer", "reviewer", "tester", "psi"):
        raise ValueError(f"Неизвестный тип чеклиста: {kind}")
    mode = (mode or "set").strip().lower()
    if mode not in ("set", "append", "update"):
        raise ValueError(f"Неизвестный режим sync: {mode} (допустимо: set, append, update)")
    raw_items = [x for x in (items or []) if isinstance(x, dict)]

    if kind == "psi" and mode != "update":
        from repository.models import PsiDocument

        registered = (
            await session.execute(
                sa.select(PsiDocument.id).where(PsiDocument.story_id == task.id).limit(1)
            )
        ).first()
        if registered is not None:
            # план ПСИ задаёт только регистрация версии: set рабочими шагами
            # ПСИ-редактора стёр 68 пунктов плана AH-384 (26.12.2026)
            raise ValueError(
                "чеклист psi — план зарегистрированного документа ПСИ: меняется только "
                "регистрацией версии (mcp__harness__register_psi), отметки пунктов — "
                "mode='update'. Свои рабочие шаги веди в kind='reviewer'."
            )

    chk = (
        await session.execute(
            sa.select(Checklist).where(Checklist.task_id == task.id, Checklist.kind == kind)
        )
    ).scalar_one_or_none()
    if chk is None:
        chk = Checklist(task_id=task.id, kind=kind)
        session.add(chk)
        await session.flush()

    if mode == "set":
        await session.execute(sa.delete(ChecklistItem).where(ChecklistItem.checklist_id == chk.id))
        pos = 0
        for entry in raw_items[:120]:
            text = str(entry.get("text") or entry.get("content") or "").strip()[:500]
            if not text:
                continue
            item_kind = "heading" if entry.get("kind") == "heading" else "item"
            if item_kind == "heading":
                lvl = max(1, min(5, int(entry.get("level") or 2)))
                session.add(
                    ChecklistItem(
                        checklist_id=chk.id,
                        position=pos,
                        kind="heading",
                        level=lvl,
                        text=text,
                    )
                )
            else:
                session.add(
                    ChecklistItem(
                        checklist_id=chk.id,
                        position=pos,
                        kind="item",
                        text=text,
                        status=_norm_sync_status(entry.get("status")),
                    )
                )
            pos += 1
    else:
        existing = (
            (
                await session.execute(
                    sa.select(ChecklistItem)
                    .where(ChecklistItem.checklist_id == chk.id)
                    .order_by(ChecklistItem.position)
                )
            )
            .scalars()
            .all()
        )
        by_pos = {i.position: i for i in existing}
        by_text = {i.text.strip().lower(): i for i in existing if i.kind == "item"}
        next_pos = (max(by_pos) + 1) if by_pos else 0

        for entry in raw_items[:120]:
            text = str(entry.get("text") or entry.get("content") or "").strip()[:500]
            new_text = str(entry.get("new_text") or "").strip()[:500]
            pos_raw = entry.get("position")
            if pos_raw is None:
                pos_raw = entry.get("item_position")
            target = None
            if mode == "update":
                if pos_raw is not None:
                    try:
                        target = by_pos.get(int(pos_raw))
                    except (TypeError, ValueError):
                        target = None
                if target is None and text:
                    target = by_text.get(text.lower())
            elif mode == "append" and text and text.lower() in by_text:
                # идемпотентный append: дубль по тексту обновляет статус, не плодит строку
                target = by_text[text.lower()]

            if target is not None:
                if entry.get("status") is not None:
                    target.status = _norm_sync_status(entry.get("status"))
                if new_text:
                    target.text = new_text
                elif mode == "update" and pos_raw is not None and text and target.text != text:
                    target.text = text
                continue

            if not text:
                continue
            item_kind = "heading" if entry.get("kind") == "heading" else "item"
            lvl = max(1, min(5, int(entry.get("level") or 2))) if item_kind == "heading" else None
            row = ChecklistItem(
                checklist_id=chk.id,
                position=next_pos,
                kind=item_kind,
                level=lvl,
                text=text,
                status=None if item_kind == "heading" else _norm_sync_status(entry.get("status")),
            )
            session.add(row)
            by_pos[next_pos] = row
            if item_kind == "item":
                by_text[text.lower()] = row
            next_pos += 1

    if kind != "psi":
        chk.source_ref_version = task.ref_version
    await session.commit()

    rows = (
        (
            await session.execute(
                sa.select(ChecklistItem)
                .where(ChecklistItem.checklist_id == chk.id)
                .order_by(ChecklistItem.position)
            )
        )
        .scalars()
        .all()
    )
    only_items = [r for r in rows if r.kind == "item"]
    done_n = sum(1 for r in only_items if r.status in ("done", "closed"))
    prog_n = sum(1 for r in only_items if r.status == "in_progress")
    return {
        "ok": True,
        "kind": kind,
        "total": len(only_items),
        "done": done_n,
        "in_progress": prog_n,
        "items": [
            {
                "position": r.position,
                "kind": r.kind,
                "text": r.text,
                "status": r.status,
                "level": r.level,
            }
            for r in rows
        ],
    }
