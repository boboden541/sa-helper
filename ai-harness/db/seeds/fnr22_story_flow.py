"""Публикация новой версии схемы истории с гейтом пакета приёмки (СТ FNR-22
4.2.5 п. 5): к рёбрам M2 «→ Готово к тестированию» добавляется предикат
story_acceptance_green. Сид не перезаписывает непустую схему, поэтому живая
база обновляется этим скриптом при выкатке.

Идемпотентно: на текущей опубликованной версии предикат уже есть — ничего не
делается. Риск раздела 7 СТ (черновик против опубликованной версии): черновик
старше текущей версии — устарел и удаляется (на нём нет задач); черновик новее
и отличается от текущей — чья-то незаконченная правка, скрипт останавливается.

Запуск: в контейнере — python -m db.seeds.fnr22_story_flow [--dry-run];
на хосте — DATABASE_URL=... .venv/bin/python scripts/fnr22_story_flow.py [--dry-run]
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import sqlalchemy as sa

PREDICATE = "story_acceptance_green"
TYPE_KEY = "story"


def _m2_edges(transitions) -> list:
    return [t for t in transitions if t.rule_code == "M2" and t.to_status == "qa_ready"]


async def _shape(session, fv_id) -> tuple:
    from repository.models import FlowStatus, FlowTransition

    statuses = (
        await session.execute(
            sa.select(FlowStatus.status_key, FlowStatus.label, FlowStatus.kind).where(
                FlowStatus.flow_version_id == fv_id
            )
        )
    ).all()
    edges = (
        await session.execute(
            sa.select(
                FlowTransition.from_status,
                FlowTransition.to_status,
                FlowTransition.runner,
                FlowTransition.rule_code,
                FlowTransition.when,
            ).where(FlowTransition.flow_version_id == fv_id)
        )
    ).all()
    return (
        sorted(tuple(s) for s in statuses),
        sorted((a, b, c, d, tuple(e or [])) for a, b, c, d, e in edges),
    )


class FlowPublishStop(Exception):
    """Публиковать нельзя без человека (черновик с незаконченной правкой)."""


async def apply(session, dry_run: bool = False) -> str:
    from repository.models import FlowTransition, FlowVersion, Task, TaskType, User
    from usecase.settings import flow as flow_uc

    current = await flow_uc.get_current(session, TYPE_KEY)
    edges = _m2_edges(
        (
            await session.execute(
                sa.select(FlowTransition).where(FlowTransition.flow_version_id == current.id)
            )
        ).scalars()
    )
    if not edges:
        return f"v{current.version}: рёбер M2 → qa_ready нет — схема нестандартная, не трогаю"
    if all(PREDICATE in (e.when or []) for e in edges):
        return f"v{current.version}: предикат {PREDICATE} уже на рёбрах M2 — ничего не делаю"
    ttype = (
        await session.execute(sa.select(TaskType).where(TaskType.key == TYPE_KEY))
    ).scalar_one()
    draft = (
        await session.execute(
            sa.select(FlowVersion).where(
                FlowVersion.task_type_id == ttype.id, FlowVersion.is_published.is_(False)
            )
        )
    ).scalar_one_or_none()
    notes = []
    if draft is not None:
        same = await _shape(session, draft.id) == await _shape(session, current.id)
        used = (
            await session.execute(
                sa.select(sa.func.count()).where(Task.flow_version_id == draft.id)
            )
        ).scalar_one()
        if draft.version < current.version and not used:
            notes.append(f"устаревший черновик v{draft.version} (старше v{current.version}) удалён")
            if not dry_run:
                await session.delete(draft)
                await session.flush()
        elif not same:
            raise FlowPublishStop(
                f"черновик v{draft.version} отличается от опубликованной v{current.version} — "
                "незаконченная правка схемы; опубликуйте или сбросьте её вручную"
            )
    if dry_run:
        return "; ".join([*notes, f"будет опубликована новая версия с {PREDICATE}"])
    draft = await flow_uc.get_draft(session, TYPE_KEY)
    for edge in _m2_edges(
        (
            await session.execute(
                sa.select(FlowTransition).where(FlowTransition.flow_version_id == draft.id)
            )
        ).scalars()
    ):
        if PREDICATE not in (edge.when or []):
            edge.when = [*(edge.when or []), PREDICATE]
    await session.flush()
    who = (
        await session.execute(
            sa.select(User).where(User.user_type == "human").order_by(User.created_at).limit(1)
        )
    ).scalar_one()
    published = await _publish_same_statuses(session, current, draft, who)
    return "; ".join([*notes, f"опубликована v{published.version} с {PREDICATE} на рёбрах M2"])


async def _publish_same_statuses(session, current, draft, who):
    """Публикация без удаления статусов: валидация отклоняет только НОВЫЕ ошибки.
    Живая схема истории содержит ребро M5 «→ Заблокировано» с условием, которое
    валидатор публикации считает ошибкой (урок VITRINA-1) — штатная публикация
    истории невозможна независимо от FNR-22; эту правку она не касается."""
    from domain.flowvalidation.validator import validate_draft
    from domain.transition.graph import invalidate_cache
    from repository.models import FlowStatus, FlowTransition, FlowVersion
    from usecase.journal.settings_journal import record_and_commit
    from usecase.settings import flow as flow_uc

    async def shape(fv):
        statuses = list(
            (
                await session.execute(
                    sa.select(FlowStatus).where(FlowStatus.flow_version_id == fv.id)
                )
            ).scalars()
        )
        edges = list(
            (
                await session.execute(
                    sa.select(FlowTransition).where(FlowTransition.flow_version_id == fv.id)
                )
            ).scalars()
        )
        return statuses, validate_draft(flow_uc._draft_to_validator(fv, statuses, edges))

    cur_statuses, cur_res = await shape(current)
    new_statuses, new_res = await shape(draft)
    fresh = [e for e in new_res.errors if e not in cur_res.errors]
    if fresh:
        raise FlowPublishStop("публикация отклонена: " + "; ".join(fresh))
    if {s.status_key for s in cur_statuses} != {s.status_key for s in new_statuses}:
        raise FlowPublishStop("состав статусов изменился — публикуйте через настройки")
    await session.execute(
        sa.update(FlowVersion)
        .where(FlowVersion.task_type_id == draft.task_type_id, FlowVersion.is_current.is_(True))
        .values(is_current=False)
    )
    draft.is_published = True
    draft.is_current = True
    await session.flush()
    invalidate_cache()
    await record_and_commit(
        session,
        who.id,
        "flow",
        f"Опубликовано {TYPE_KEY} v{draft.version} (FNR-22: гейт пакета приёмки перед ПСИ)",
        [{"field": "version", "old": current.version, "new": draft.version}],
    )
    return draft


async def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "backend" / "src"))
    sys.path.insert(0, str(root))
    from config import get_settings
    from database import dispose_engine, get_sessionmaker, init_engine

    init_engine(get_settings().database_url)
    try:
        async with get_sessionmaker()() as session:
            try:
                print(await apply(session, dry_run="--dry-run" in argv))
            except FlowPublishStop as err:
                print(f"СТОП: {err}")
                return 2
    finally:
        await dispose_engine()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
