"""Пересчёт статуса истории по дочерним задачам/багам (вызывается демоном на тике
и юзкейсами, меняющими статусы детей)."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import AppSetting, Task, TaskType
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.task.transition import TransitionDenied, apply_transition


async def recompute_story_mirroring(
    session: AsyncSession, story: Task, commit: bool = True
) -> str | None:
    """Возвращает правило сработавшего перехода ('M1'…) или None; один переход за вызов.

    Защёлки (task.auto_latches): ребро не применяется повторно при тех же фактах —
    пара «туда/обратно» с одновременно истинными условиями состояния больше не
    гоняет историю по кругу каждый тик. Факты изменились (зарегистрирована новая
    версия документа, поменялся состав детей) — защёлка перезаряжается и ребро
    снова работает. Любой не-автоматический переход задачи сбрасывает защёлки
    (transition.py) — вмешательство = новая отправная точка."""
    type_key = (
        await session.execute(sa.select(TaskType.key).where(TaskType.id == story.task_type_id))
    ).scalar_one_or_none()
    if type_key != "story":
        return None
    # ФНР-16: семантика автопереходов — данные на рёбрах (when), движок универсальный.
    # Факты для предикатов собираются в MirrorCtx пачкой (без N+1).
    from domain.mirroring.ctx import MirrorCtx
    from domain.mirroring.engine import decide_mirror, recharge_latches
    from domain.transition.graph import load_graph
    from repository.models import Checklist, PsiDocument

    from usecase.story.reference import psi_plan_ref_version
    from usecase.story.story_pack import PACK_ABSENT, story_pack_state
    from usecase.task.transition import task_flow_version_id

    fv_id = await task_flow_version_id(session, story)
    children = (
        (
            await session.execute(
                sa.select(Task.status_key)
                .where(Task.story_id == story.id)
                .order_by(Task.status_key)
            )
        )
        .scalars()
        .all()
    )
    # факты ревью и версии документа — при ЛЮБОМ статусе: отпечаток ребра
    # обязан быть стабильным независимо от того, откуда его считают
    chk = (
        await session.execute(
            sa.select(Checklist).where(Checklist.task_id == story.id, Checklist.kind == "psi")
        )
    ).scalar_one_or_none()
    manager_latest = (
        await session.execute(
            sa.select(sa.func.max(PsiDocument.version)).where(PsiDocument.story_id == story.id)
        )
    ).scalar_one()
    ctx = MirrorCtx(
        story_status=story.status_key,
        children=list(children),
        blocked_rule=story.blocked_rule,
        ref_version=story.ref_version or 1,
        psi_plan_ref=await psi_plan_ref_version(session, story.id),
        psi_doc_version=manager_latest,
        manager_state=chk.manager_review_state if chk else None,
        manager_review_version=chk.manager_review_version if chk else None,
        manager_latest=manager_latest,
        story_kind=type_key,
        story_pack=await story_pack_state(session, story.id),
    )

    graph = await load_graph(session, fv_id)
    latches = dict(story.auto_latches or {})
    latches = await recharge_latches(graph, ctx, latches)
    decision = await decide_mirror(session, story, fv_id, ctx, latches)
    if decision is None:
        if latches != (story.auto_latches or {}):
            story.auto_latches = latches
            if commit:
                await session.commit()
        return None

    key = f"{decision.from_status}->{decision.to_status}"
    if decision.blocked:
        latch = latches.get(key) or {}
        if not latch.get("notified"):
            from repository.models import Chronicle

            story.auto_latches = {**latches, key: {**latch, "notified": True}}
            session.add(
                Chronicle(
                    task_id=story.id,
                    event_type="transition",
                    author_kind="auto",
                    rule_code="AUTO_LATCH",
                    message=(
                        f"Автопереход по правилу {decision.rule_code or decision.to_status} "
                        "отложен: факты не менялись с прошлого применения "
                        "(защита от цикла автопереходов)"
                    ),
                )
            )
            if commit:
                await session.commit()
        return None

    try:
        task = await apply_transition(
            session,
            None,
            story.code,
            decision.to_status,
            subject_kind="auto",
            rule_code=decision.rule_code,
            commit=False,
        )
    except TransitionDenied:
        if commit:
            await session.commit()  # защёлки/перезарядка тоже результат тика
        return None  # ребро отсутствует в версии задачи — пересчёт ничего не меняет
    if decision.rule_code == "M2" and ctx.story_pack == PACK_ABSENT:
        # FNR-22 4.2.5 п. 7: история без пакета приёмки идёт к ПСИ как раньше
        from repository.models import Chronicle

        session.add(
            Chronicle(
                task_id=story.id,
                event_type="agent",
                author_kind="auto",
                rule_code="STORY_PACK",
                message="Пакет приёмки истории отсутствует — гейт перед ПСИ проверил "
                "только закрытие дочерних задач",
            )
        )
    # защёлка применяется тем же коммитом, что и переход (инвариант 0021)
    task.auto_latches = {
        **latches,
        key: {"fp": decision.fingerprint, "armed": False, "notified": False},
    }
    if commit:
        await session.commit()
    return decision.rule_code


async def apply_m4(
    session: AsyncSession, story: Task, failed_positions: list[int] | None = None
) -> None:
    """Событийное правило M4: тестирование/ПСИ завершились замечаниями, баги заведены.

    Счётчик циклов по M4; лимит (по умолчанию 5) → blocked «цикл не сходится» (ФТ-ah-36).
    Причину блокировки заполняем на карточку: apply_transition сбрасывает
    blocked_reason — без этого карточка блокируется с пустой причиной
    (AH-278, 16.12: владелец не увидел, почему история заблокирована).
    """
    raw = (
        await session.execute(
            sa.select(AppSetting.value).where(AppSetting.key == "rework.cycle_limit")
        )
    ).scalar_one_or_none()
    # настройка живёт только в сиде: чистая установка без сидов → NoResultFound 500
    # — дефолт 5 из сигнатуры правила (ФТ-ah-36) вместо падения (анализ 11.11.2026)
    try:
        limit = int(str(raw).strip()) if raw not in (None, "") else 5
    except ValueError:
        limit = 5
    story.m4_count += 1
    if story.m4_count >= limit:
        story.status_key = "blocked"
        story.blocked_rule = "M4"
        story.blocked_reason = (
            f"Цикл не сходится: {story.m4_count} циклов доработки (лимит {limit}) — "
            "нужно участие человека"
        )
        story.auto_latches = {}  # вмешательство автоматики-блокера — с чистого листа
        session.add(_chronicle(story.id, "M4", f"Автоблокировка: {story.blocked_reason}"))
    else:
        if story.status_key != "blocked":
            positions = ", ".join(f"П.{n}" for n in (failed_positions or []))
            reason = (
                f"Цикл доработки {story.m4_count}: пункты ПСИ не пройдены"
                + (f" — {positions}" if positions else "")
                + "; баги заведены и привязаны к пунктам. Разблокировка — "
                "после починки багов и повторного тестирования"
            )
            task = await apply_transition(
                session,
                None,
                story.code,
                "blocked",
                subject_kind="auto",
                rule_code="M4",
                commit=False,
            )
            task.blocked_reason = reason
            session.add(_chronicle(story.id, "M4", f"Автоблокировка: {reason}"))
            await session.commit()
        else:
            session.add(
                _chronicle(story.id, "M4", f"Цикл доработки {story.m4_count} (лимит {limit})")
            )
    await session.commit()


def _chronicle(task_id, rule: str, message: str):
    from repository.models import Chronicle

    return Chronicle(
        task_id=task_id,
        event_type="transition",
        author_kind="auto",
        rule_code=rule,
        message=message,
    )
