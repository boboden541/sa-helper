"""Контур flow: рабочая копия, публикация с валидацией, миграции, пресеты (СТ §4.4.1)."""

from __future__ import annotations

import sqlalchemy as sa
import yaml
from domain.flowvalidation.validator import FlowDraft, validate_draft
from domain.model.validators import DomainError
from domain.transition.graph import invalidate_cache
from repository.models import (
    Chronicle,
    FlowPreset,
    FlowStatus,
    FlowTransition,
    FlowVersion,
    Notification,
    Task,
    TaskType,
    User,
)
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.journal.settings_journal import record_and_commit


async def _type_by_key(session: AsyncSession, type_key: str) -> TaskType:
    ttype = (
        await session.execute(sa.select(TaskType).where(TaskType.key == type_key))
    ).scalar_one_or_none()
    if ttype is None:
        raise DomainError(f"Тип задачи {type_key!r} не найден", field="type")
    return ttype


async def get_current(session: AsyncSession, type_key: str) -> FlowVersion:
    ttype = await _type_by_key(session, type_key)
    fv = (
        await session.execute(
            sa.select(FlowVersion).where(
                FlowVersion.task_type_id == ttype.id,
                FlowVersion.is_current.is_(True),
                FlowVersion.is_published.is_(True),
            )
        )
    ).scalar_one_or_none()
    if fv is None:
        raise DomainError(f"У типа {type_key} нет опубликованной версии flow")
    return fv


async def get_draft(session: AsyncSession, type_key: str) -> FlowVersion:
    """Рабочая копия: единственная неопубликованная версия типа; создаётся
    копированием текущей при первом начале правки (решение 25.10.2026)."""
    ttype = await _type_by_key(session, type_key)
    draft = (
        await session.execute(
            sa.select(FlowVersion).where(
                FlowVersion.task_type_id == ttype.id, FlowVersion.is_published.is_(False)
            )
        )
    ).scalar_one_or_none()
    if draft is not None:
        return draft
    current = await get_current(session, type_key)
    next_version = (
        await session.execute(
            sa.select(sa.func.max(FlowVersion.version)).where(FlowVersion.task_type_id == ttype.id)
        )
    ).scalar_one() + 1
    draft = FlowVersion(
        task_type_id=ttype.id,
        version=next_version,
        is_current=False,
        is_published=False,
        created_by=current.created_by,
    )
    session.add(draft)
    await session.flush()
    for st in (
        await session.execute(sa.select(FlowStatus).where(FlowStatus.flow_version_id == current.id))
    ).scalars():
        session.add(
            FlowStatus(
                flow_version_id=draft.id,
                status_key=st.status_key,
                label=st.label,
                stage_desc=st.stage_desc,
                checklist_gate=st.checklist_gate,
                is_entry=st.is_entry,
                is_terminal=st.is_terminal,
                is_blocking=st.is_blocking,
                alias_column_id=st.alias_column_id,
                position=st.position,
                kind=st.kind,
                behaviors=list(st.behaviors or []),
            )
        )
    for tr in (
        await session.execute(
            sa.select(FlowTransition).where(FlowTransition.flow_version_id == current.id)
        )
    ).scalars():
        session.add(
            FlowTransition(
                flow_version_id=draft.id,
                from_status=tr.from_status,
                to_status=tr.to_status,
                runner=tr.runner,
                display=tr.display,
                cond_checklist=tr.cond_checklist,
                cond_links=tr.cond_links,
                cond_artifact=tr.cond_artifact,
                rule_code=tr.rule_code,
                when=list(tr.when or []),
            )
        )
    await session.commit()
    return draft


async def save_draft(session: AsyncSession, type_key: str, definition: dict) -> FlowVersion:
    """Перезаписывает рабочую копию (граф и таблица редактируют одну копию)."""
    draft = await get_draft(session, type_key)
    await session.execute(sa.delete(FlowStatus).where(FlowStatus.flow_version_id == draft.id))
    await session.execute(
        sa.delete(FlowTransition).where(FlowTransition.flow_version_id == draft.id)
    )
    await session.flush()
    # привязка к колонке доски: редактор присылает id, пресеты — ключ колонки
    # из YAML («pending», «progress», …); резолвим все три формы
    cols = (await session.execute(sa.text("SELECT id, label FROM alias_column"))).all()
    by_label = {label: str(cid) for cid, label in cols}
    known_ids = {str(cid) for cid, _ in cols}
    try:
        from db.seeds.flow_seed import ALIAS_COLUMNS

        by_yaml_key = {
            key: str(by_label[label]) for key, label, _, _ in ALIAS_COLUMNS if label in by_label
        }
    except Exception:  # noqa: BLE001 — сиды недоступны (нестандартная установка)
        by_yaml_key = {}

    def _col_id(st: dict) -> str | None:
        raw = str(st.get("alias_column_id") or st.get("alias") or "").strip()
        if not raw:
            return None
        return raw if raw in known_ids else (by_label.get(raw) or by_yaml_key.get(raw))

    for _pos, st in enumerate(definition["statuses"]):
        session.add(
            FlowStatus(
                flow_version_id=draft.id,
                status_key=st["key"],
                label=st["label"],
                stage_desc=st.get("stage_desc"),
                checklist_gate=st.get("gate"),
                is_entry=bool(st.get("entry")),
                is_terminal=bool(st.get("terminal")),
                is_blocking=bool(st.get("blocking")),
                alias_column_id=_col_id(st),
                kind=st.get("kind"),
                behaviors=list(st.get("behaviors") or []),
                position=_pos,
            )
        )
    await session.flush()
    for tr in definition["transitions"]:
        session.add(
            FlowTransition(
                flow_version_id=draft.id,
                from_status=tr["from"],
                to_status=tr["to"],
                runner=tr["runner"],
                display=tr.get("display", ""),
                cond_checklist=tr.get("cond_checklist", True),
                cond_links=tr.get("cond_links", True),
                cond_artifact=tr.get("cond_artifact", False),
                rule_code=tr.get("rule"),
                when=list(tr.get("when") or []),
            )
        )
    await session.commit()
    return draft


def _draft_to_validator(
    draft: FlowVersion, statuses: list[FlowStatus], transitions: list[FlowTransition]
) -> FlowDraft:
    return FlowDraft(
        statuses=[
            {
                "key": s.status_key,
                "label": s.label,
                "alias": str(s.alias_column_id or ""),
                "is_entry": s.is_entry,
                "is_terminal": s.is_terminal,
                "is_blocking": s.is_blocking,
            }
            for s in statuses
        ],
        transitions=[
            {
                "from": t.from_status,
                "to": t.to_status,
                "runner": t.runner,
                "display": t.display,
                "when": list(getattr(t, "when", None) or []),
            }
            for t in transitions
        ],
    )


async def publish(
    session: AsyncSession, type_key: str, who: User, migrations: dict[str, str] | None = None
) -> FlowVersion:
    """Публикация: валидация → версия становится текущей; задачи «в полёте»
    со статусами вне новой версии мигрируют на приёмники (ФТ-ah-56)."""
    draft = await get_draft(session, type_key)
    statuses = list(
        (
            await session.execute(
                sa.select(FlowStatus).where(FlowStatus.flow_version_id == draft.id)
            )
        ).scalars()
    )
    transitions = list(
        (
            await session.execute(
                sa.select(FlowTransition).where(FlowTransition.flow_version_id == draft.id)
            )
        ).scalars()
    )

    result = validate_draft(_draft_to_validator(draft, statuses, transitions))
    if not result.ok:
        raise DomainError(
            "Публикация отклонена: " + "; ".join(result.errors),
            tech="\n".join(result.errors)
            + ("\nПредупреждения: " + "; ".join(result.warnings) if result.warnings else ""),
        )

    current = await get_current(session, type_key)
    prev_status_keys = set(
        (
            await session.execute(
                sa.select(FlowStatus.status_key).where(FlowStatus.flow_version_id == current.id)
            )
        ).scalars()
    )
    new_keys = {s.status_key for s in statuses}
    removed = prev_status_keys - new_keys

    # проверка приёмников ДО мутаций: отказ не оставляет сессию грязной.
    # Задачи живут по CURRENT-версии (решение владельца 28.10.2026), поэтому
    # «занятость» статуса считаем по типу задачи, а не по хранящейся версии
    occupied = set(
        (
            await session.execute(
                sa.select(Task.status_key).where(
                    Task.task_type_id == draft.task_type_id, Task.status_key.in_(removed)
                )
            )
        ).scalars()
    )
    migrations = dict(migrations or {})
    if removed:
        missing = [s for s in occupied if s not in migrations]
        if missing:
            raise DomainError(
                "Публикация удаляет статусы с задачами «в полёте»: назначьте статус-приёмники для "
                + ", ".join(sorted(missing)),
                tech=f"removed={sorted(removed)}, migrations={migrations}",
            )

        # целевой статус приёмника должен существовать в новой версии: раньше
        # опечатка в migrations уезжала в task.status_key, и задача 500-ила
        # на каждом переводе (KeyError в graph.statuses), невосстановимо из UI
        # (анализ 11.11.2026)
        bad = {k: v for k, v in migrations.items() if v not in new_keys}
        if bad:
            raise DomainError(
                "Миграция указывает на несуществующий целевой статус: "
                + ", ".join(f"{k} → {v}" for k, v in sorted(bad.items()))
                + " — исправьте статус-приёмники",
                tech=f"statuses={sorted(new_keys)}, migrations={migrations}",
            )

    await session.execute(
        sa.update(FlowVersion)
        .where(FlowVersion.task_type_id == draft.task_type_id, FlowVersion.is_current.is_(True))
        .values(is_current=False)
    )
    draft.is_published = True
    draft.is_current = True
    await session.flush()
    invalidate_cache()

    # миграция задач «в полёте» (ФТ-ah-56, раздел 14): по ТИПУ задачи, не по
    # хранящейся версии — задачи всегда живут по current (решение 28.10.2026)
    migrated = 0
    if removed:
        in_flight = (
            (
                await session.execute(
                    sa.select(Task).where(
                        Task.task_type_id == draft.task_type_id, Task.status_key.in_(removed)
                    )
                )
            )
            .scalars()
            .all()
        )
        for task in in_flight:
            old_status = task.status_key
            task.flow_version_id = draft.id
            task.status_key = migrations[old_status]
            session.add(
                Chronicle(
                    task_id=task.id,
                    event_type="transition",
                    author_kind="auto",
                    rule_code="MIG",
                    message=f"Миграция flow: статус «{old_status}» → «{task.status_key}» "
                    f"(публикация v{draft.version})",
                )
            )
            await session.execute(
                sa.update(Notification)
                .where(Notification.code == task.code, Notification.resolved_at.is_(None))
                .values(resolved_at=sa.func.now())
            )
            migrated += 1

    await record_and_commit(
        session,
        who.id,
        "flow",
        f"Опубликовано {type_key} v{draft.version}"
        + (f", мигрировано задач: {migrated}" if migrated else ""),
        [{"field": "version", "old": current.version, "new": draft.version}],
    )
    return draft


async def list_presets(session: AsyncSession) -> list[FlowPreset]:
    return list((await session.execute(sa.select(FlowPreset).order_by(FlowPreset.name))).scalars())


async def import_preset(
    session: AsyncSession, name: str, definition_yaml: str, description: str | None = None
) -> FlowPreset:
    """Импорт YAML-пресета (ФТ-ah-57): валиден по тем же правилам."""
    definition = yaml.safe_load(definition_yaml)
    result = validate_draft(
        FlowDraft(
            statuses=[{**s, "alias": s.get("alias", "x")} for s in definition["statuses"]],
            transitions=definition["transitions"],
        )
    )
    if not result.ok:
        raise DomainError("Пресет не прошёл валидацию: " + "; ".join(result.errors))
    preset = FlowPreset(
        name=name, description=description, definition=definition_yaml, is_builtin=False
    )
    session.add(preset)
    await session.commit()
    return preset


async def reset_builtin(
    session: AsyncSession, type_key: str, who: User, migrations: dict[str, str] | None = None
) -> FlowVersion:
    """Сброс к встроенному пресету — через новую версию, история не переписывается.
    migrations: статус-приёмники для задач «в полёте» на удаляемых статусах (ФТ-ah-56);
    без них публикация откажется, если такие задачи есть."""
    from db.seeds.flow_seed import PRESETS_DIR

    path = PRESETS_DIR / f"{type_key}.yaml"
    if not path.exists():
        raise DomainError(f"Встроенный пресет {type_key!r} не найден")
    definition = yaml.safe_load(path.read_text(encoding="utf-8"))
    await get_draft(session, type_key)  # гарантирует наличие черновой механики версий
    ttype = await _type_by_key(session, type_key)
    _ = (  # гвард: черновая версия должна существовать (нет — NoResultFound)
        await session.execute(
            sa.select(FlowVersion).where(
                FlowVersion.task_type_id == ttype.id, FlowVersion.is_published.is_(False)
            )
        )
    ).scalar_one()
    await save_draft(session, type_key, definition)
    return await publish(session, type_key, who, migrations=migrations)


# ---------- вынесено из контроллера (анализ 03.11.2026: бизнес-логика в usecase) ----------


async def create_task_type(session, actor, key: str, label: str, clone_from: str) -> dict:
    """Мастер «+ тип задачи»: тип + flow из пресета-основы (ФТ-ah-57)."""
    import re

    import yaml

    from db.seeds.flow_seed import PRESETS_DIR, publish_preset

    if not re.match(r"^[a-z0-9_]+$", key or ""):
        raise DomainError("Ключ типа: строчные латиница, цифры, _", field="key")
    if (
        await session.execute(
            sa.select(sa.func.count()).select_from(TaskType).where(TaskType.key == key)
        )
    ).scalar_one():
        raise DomainError(f"Тип {key!r} уже существует", field="key")
    base = (
        await session.execute(sa.select(TaskType).where(TaskType.key == clone_from))
    ).scalar_one_or_none()
    if base is None:
        raise DomainError(f"Пресет-основа {clone_from!r} не найдена", field="cloneFrom")
    preset_path = PRESETS_DIR / f"{clone_from}.yaml"
    if not preset_path.exists():
        raise DomainError("Встроенный пресет-основа не найден", field="cloneFrom")
    ttype = TaskType(key=key, label=label.strip()[:64] or key, is_builtin=False)
    session.add(ttype)
    await session.flush()
    definition = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    await publish_preset(session, ttype, definition, actor)
    return {"key": ttype.key, "label": ttype.label}


async def assign_status_alias(
    session, actor, type_key: str, status_key: str, alias_column_id: str | None
) -> dict:
    """Назначение статуса колонке доски (colmap-панель, ФТ-ah-67)."""
    fv = await get_current(session, type_key)
    st = (
        await session.execute(
            sa.select(FlowStatus).where(
                FlowStatus.flow_version_id == fv.id, FlowStatus.status_key == status_key
            )
        )
    ).scalar_one_or_none()
    if st is None:
        raise DomainError(f"Статус {status_key!r} не найден", field="statusKey")
    old_col = str(st.alias_column_id or "")
    new_col = alias_column_id or ""
    if old_col == new_col:
        return {"ok": True, "changed": False}
    st.alias_column_id = alias_column_id or None
    from domain.transition.graph import invalidate_cache

    invalidate_cache()
    from usecase.journal.settings_journal import record_and_commit

    await record_and_commit(
        session,
        actor.id,
        "board",
        f"Статус «{st.label}» → колонка",
        [{"field": "alias", "old": old_col[:8], "new": new_col[:8]}],
    )
    return {"ok": True, "changed": True}


async def all_statuses_by_type(session) -> list[dict]:
    """Все статусы всех типов с alias-привязками — для colmap-панели и доски
    (порядок, класс стадии и флаги: terminal / blocking / entry / closed)."""
    from domain.mirroring.predicates import CHILD_CLOSED

    types = (await session.execute(sa.select(TaskType).order_by(TaskType.id))).scalars().all()
    out: list[dict] = []
    for tt in types:
        fv = (
            await session.execute(
                sa.select(FlowVersion).where(
                    FlowVersion.task_type_id == tt.id,
                    FlowVersion.is_current.is_(True),
                    FlowVersion.is_published.is_(True),
                )
            )
        ).scalar_one_or_none()
        if fv is None:
            continue
        sts = (
            (
                await session.execute(
                    sa.select(FlowStatus)
                    .where(FlowStatus.flow_version_id == fv.id)
                    .order_by(FlowStatus.position.asc().nullslast(), FlowStatus.id)
                )
            )
            .scalars()
            .all()
        )
        out.append(
            {
                "type": tt.key,
                "typeLabel": tt.label,
                "statuses": [
                    {
                        "key": s.status_key,
                        "label": s.label,
                        "terminal": bool(s.is_terminal),
                        # «закрытый» ребёнок истории — канон домена (CHILD_CLOSED):
                        # шире терминального (Готово до архивирования — уже закрыт)
                        "closed": bool(s.is_terminal) or s.status_key in CHILD_CLOSED,
                        "blocking": bool(s.is_blocking),
                        "entry": bool(s.is_entry),
                        "kind": s.kind,
                        "position": s.position,
                        "aliasColumnId": str(s.alias_column_id or ""),
                    }
                    for s in sts
                ],
            }
        )
    return out
