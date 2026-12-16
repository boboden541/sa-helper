"""AC-4.2.2.1…3 / ФТ-ah-20, ФТ-ah-36: зеркалирование M1–M6 и лимит циклов."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Chronicle, Task, User
from usecase.story.mirror import apply_m4, recompute_story_mirroring
from usecase.task.create_task import CreateTaskInput, create_task


def _inp(**kw):
    base = dict(
        project_mnemonic="AH",
        type_key="common_task",
        title="Дочерняя",
        priority="medium",
        author_tag="by_human",
    )
    base.update(kw)
    return CreateTaskInput(**base)


async def _status(session, code, status):
    await session.execute(sa.update(Task).where(Task.code == code).values(status_key=status))
    await session.commit()


async def _story(session, actor, title="История зеркала") -> Task:
    s = await create_task(session, actor, _inp(type_key="story", title=title))
    story = (await session.execute(sa.select(Task).where(Task.code == s.code))).scalar_one()
    await _status(session, s.code, "todo")
    story.status_key = "todo"
    return story


async def _refresh(session, story: Task) -> Task:
    await session.commit()
    return (await session.execute(sa.select(Task).where(Task.id == story.id))).scalar_one()


async def test_m2_then_m3_two_chronicle_events(session, actor_id):
    """AC-4.2.2.1: закрытие последней дочерней — qa ready (M2), следующим вызовом —
    in testing (M3); в хрониках два события с номерами правил."""
    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    child = await create_task(session, actor, _inp(story_code=story.code))

    # ребёнок в pending — история остаётся в todo (нет активных детей)
    assert await recompute_story_mirroring(session, story) is None

    await _status(session, child.code, "in_progress")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M1" and story.status_key == "in_progress"

    await _status(session, child.code, "done")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M2" and story.status_key == "qa_ready"

    # ФТ-FNR14-04: без актуального плана ПСИ M3 не срабатывает (история ждёт ПСИ-составителя)
    assert await recompute_story_mirroring(session, story) is None
    story = await _refresh(session, story)
    assert story.status_key == "qa_ready"

    # Регистрируем актуальную версию плана ПСИ
    from usecase.story.psi import create_version

    await create_version(
        session,
        story.code,
        actor,
        [{"heading": "Раздел", "items": [{"action": "Шаг 1", "expected": "Успех"}]}],
    )

    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M3a" and story.status_key == "psi_review"

    # M3b: ревизия одобрила текущую версию → in_testing (ФНР-15 4.8)
    from repository.models import Checklist

    chk = (
        await session.execute(
            sa.select(Checklist).where(Checklist.task_id == story.id, Checklist.kind == "psi")
        )
    ).scalar_one()
    chk.manager_review_version = 1
    chk.manager_review_state = "approved"
    await session.commit()
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M3b" and story.status_key == "in_testing"

    rules = (
        (
            await session.execute(
                sa.select(Chronicle.rule_code)
                .where(
                    Chronicle.task_id == story.id,
                    Chronicle.event_type == "transition",
                    Chronicle.author_kind == "auto",
                )
                .order_by(Chronicle.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert rules[-3:] == ["M2", "M3a", "M3b"]  # ФНР-15: цепочка с ревизией ПСИ


async def test_m1_any_child_in_work(session, actor_id):
    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    child = await create_task(session, actor, _inp(story_code=story.code))
    await _status(session, child.code, "in_progress")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M1" and story.status_key == "in_progress"


async def test_m1_wins_on_competition(session, actor_id):
    """AC-4.2.2.3: одновременные условия M1 и M2 — побеждает M1."""
    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    c1 = await create_task(session, actor, _inp(story_code=story.code))
    c2 = await create_task(session, actor, _inp(story_code=story.code))
    await _status(session, c1.code, "done")
    await _status(session, c2.code, "in_progress")  # есть активный → M1, не M2
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M1" and story.status_key == "in_progress"


async def test_m5_all_children_blocked(session, actor_id):
    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    c1 = await create_task(session, actor, _inp(story_code=story.code))
    c2 = await create_task(session, actor, _inp(story_code=story.code))
    await _status(session, c1.code, "in_progress")
    await _status(session, c2.code, "in_progress")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M1"
    await _status(session, c1.code, "blocked")
    await _status(session, c2.code, "blocked")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M5" and story.status_key == "blocked"


async def test_m4_cycle_limit(session, actor_id):
    """AC-4.2.2.2: M4 → blocked; M1 возврат; пятый M4 → blocked «цикл не сходится»."""
    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    story = await _refresh(session, story)
    await session.execute(
        sa.update(Task).where(Task.id == story.id).values(status_key="in_testing")
    )
    await session.commit()

    for cycle in range(5):
        story = await _refresh(session, story)
        await apply_m4(session, story)
        story = await _refresh(session, story)
        if cycle < 4:
            assert story.status_key == "blocked"
            assert "цикл" not in (story.blocked_reason or "")
            # работа по багу возобновилась → M1 вернёт in progress
            await session.execute(
                sa.update(Task).where(Task.id == story.id).values(status_key="in_progress")
            )
            await session.commit()

    story = await _refresh(session, story)
    assert story.status_key == "blocked"
    assert "цикл не сходится" in story.blocked_reason.lower()
    assert story.m4_count == 5


async def test_m2_from_blocked_requires_m5(session, actor_id):
    """Инцидент VITRINA-1 (ночь 02→03.11.2026): история, заблокированная по
    своей вине (RUN_LIMIT/исчерпание попыток), воскресала правилом M2 «из
    blocked» каждый тик — blocked → qa ready → in testing → blocked, 1300
    записей в хронике за ночь. Гейт: из blocked M2 поднимает историю только
    когда блокер был «детский» (M5), т.е. blocked_rule == 'M5'."""

    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    child = await create_task(session, actor, _inp(story_code=story.code))
    await _status(session, child.code, "done")
    await recompute_story_mirroring(session, story)  # M1? нет: ребёнок done, история todo → None
    story = await _refresh(session, story)
    await session.execute(
        sa.update(Task)
        .where(Task.id == story.id)
        .values(
            status_key="blocked", blocked_rule="RUN_LIMIT", blocked_reason="исчерпан лимит прогонов"
        )
    )
    await session.commit()
    story = await _refresh(session, story)

    assert await recompute_story_mirroring(session, story) is None, "самоблок не воскресает M2"
    story = await _refresh(session, story)
    assert story.status_key == "blocked", "история остаётся в blocked"

    # M1 из blocked по-прежнему работает: ребёнок в работе → in_progress
    await _status(session, child.code, "in_progress")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M1" and story.status_key == "in_progress"

    # легитимный путь M2-из-blocked: блокер был M5, дети закрыты → qa_ready
    story = await _refresh(session, story)
    await session.execute(
        sa.update(Task).where(Task.id == story.id).values(status_key="blocked", blocked_rule="M5")
    )
    await session.commit()
    await _status(session, child.code, "done")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M2" and story.status_key == "qa_ready"


# --- защёлки авто-рёбер (анти-цикл) ------------------------------------------


async def _story_with_rejected_psi(session, actor, title="История защёлки") -> Task:
    """История на psi_review: план ПСИ v1 зарегистрирован, ревизия отклонила."""
    from usecase.story.psi import create_version, set_manager_review

    story = await _story(session, actor, title=title)
    await create_version(
        session,
        story.code,
        actor,
        [{"heading": "Раздел", "items": [{"action": "Шаг 1", "expected": "Успех"}]}],
    )
    await set_manager_review(session, story.code, actor, False, "невоспроизводим")
    await _status(session, story.code, "psi_review")
    return await _refresh(session, story)


async def test_latch_stops_m3_flap(session, actor_id):
    """Хлопок qa_ready↔psi_review устранён двумя слоями: (1) предикат M3a
    гашен отклонённой последней версией (фикс AH-278 16.12) — после M3c
    ревизия не перезаводится вовсе; (2) применённое ребро защёлкивается при
    неизменных фактах — M3c не отработает повторно до изменения фактов."""
    actor = await session.get(User, actor_id)
    story = await _story_with_rejected_psi(session, actor)

    rule = await recompute_story_mirroring(session, story)  # M3c → qa_ready
    story = await _refresh(session, story)
    assert rule == "M3c" and story.status_key == "qa_ready"
    assert story.auto_latches, "применённое ребро защёлкнуто"

    for _ in range(3):  # тики при тех же фактах — тишина, хлопка нет
        rule = await recompute_story_mirroring(session, story)
        story = await _refresh(session, story)
        assert rule is None, "M3a гашен предикатом rejected-версии"
        assert story.status_key == "qa_ready"

    assert len(story.auto_latches or {}) == 1  # защёлкнуто применённое M3c


async def test_latch_recharges_on_new_psi_version(session, actor_id):
    """Перезарядка: составитель зарегистрировал новую версию документа —
    факты изменились; версионный вердикт «rejected» старой версии M3c
    не возвращает, история ждёт ревизии свежей версии."""
    from usecase.story.psi import create_version, set_manager_review

    actor = await session.get(User, actor_id)
    story = await _story_with_rejected_psi(session, actor)
    await recompute_story_mirroring(session, story)  # M3c → qa_ready
    story = await _refresh(session, story)
    # фикс AH-278 (16.12): rejected последней версии гасит M3a — история
    # ожидает составителя, а не ходит по кругу
    assert await recompute_story_mirroring(session, story) is None
    story = await _refresh(session, story)
    assert story.status_key == "qa_ready"

    await create_version(
        session,
        story.code,
        actor,
        [{"heading": "Раздел 2", "items": [{"action": "Шаг 2", "expected": "Успех"}]}],
    )
    story = await _refresh(session, story)
    # новая версия открыла M3a (гашение снялось) — история на ревизии v2;
    # вердикт «rejected» относится к v1 (review_version=1, latest=2) — M3c не срабатывает
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M3a" and story.status_key == "psi_review"

    await set_manager_review(session, story.code, actor, False, "v2 тоже невоспроизводим")
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M3c" and story.status_key == "qa_ready"


async def test_latches_cleared_on_human_transition(session, actor_id):
    """Форс человека сбрасывает защёлки: вмешательство — новая отправная точка."""
    from usecase.task.transition import apply_force

    actor = await session.get(User, actor_id)
    story = await _story_with_rejected_psi(session, actor)
    await recompute_story_mirroring(session, story)  # M3c → qa_ready (защёлка записана)
    story = await _refresh(session, story)
    assert story.auto_latches

    await apply_force(session, actor, story.code, "psi_review", "вернуть на ревизию")
    story = await _refresh(session, story)
    assert story.auto_latches == {}


def test_predicate_uses_declared():
    """Каждый предикат декларирует только существующие поля MirrorCtx:
    по uses движок строит отпечаток фактов ребра."""
    import dataclasses

    from domain.mirroring import predicates
    from domain.mirroring.ctx import MirrorCtx

    fields = {f.name for f in dataclasses.fields(MirrorCtx)}
    for name, p in predicates.REGISTRY.items():
        assert set(p.uses) <= fields, f"предикат {name}: uses {p.uses} вне MirrorCtx"


def test_edge_fingerprint_sensitive_and_stable():
    """Отпечаток стабилен при тех же фактах и меняется при изменении любой
    из используемых предикатами величин; неизвестное поле ctx — не ошибка."""
    from domain.mirroring.ctx import MirrorCtx
    from domain.mirroring.engine import edge_fingerprint
    from domain.transition.graph import Edge

    edge = Edge(
        from_status="qa_ready",
        to_status="psi_review",
        runner="auto",
        display="",
        rule_code="M3a",
        cond_checklist=False,
        cond_links=False,
        cond_artifact=False,
        when=("psi_plan_registered_current",),
    )
    base = dict(
        story_status="qa_ready",
        children=["done"],
        blocked_rule=None,
        ref_version=1,
        psi_plan_ref=1,
        psi_doc_version=1,
        manager_state=None,
        manager_review_version=None,
        manager_latest=1,
        story_kind="story",
    )
    fp1 = edge_fingerprint(edge, MirrorCtx(**base))
    fp2 = edge_fingerprint(edge, MirrorCtx(**base))
    assert fp1 == fp2

    changed = dict(base, psi_doc_version=2)
    assert edge_fingerprint(edge, MirrorCtx(**changed)) != fp1

    changed_ref = dict(base, ref_version=2)
    assert edge_fingerprint(edge, MirrorCtx(**changed_ref)) != fp1

    # вне списка uses поля отпечаток не меняют
    other = dict(base, story_kind="common")
    assert edge_fingerprint(edge, MirrorCtx(**other)) == fp1

    # manager_state в uses M3a с фикса AH-278 (16.12): rejected гасит ребро
    changed_manager = dict(base, manager_state="rejected")
    assert edge_fingerprint(edge, MirrorCtx(**changed_manager)) != fp1


async def test_m3a_gashed_by_rejection_of_latest_version(session, actor_id):
    """Фикс AH-278 (16.12): «rejected» последней версии гасит M3a — возврат
    составителю не перезаводит ревизию мгновенно (хлопок qa_ready↔psi_review
    каждый тик; вторая защита — защёлки — лишь откладывала переводы). Новая
    версия документа от составителя снова открывает M3a."""
    from usecase.story.psi import create_version

    actor = await session.get(User, actor_id)
    story = await _story_with_rejected_psi(session, actor)
    await recompute_story_mirroring(session, story)  # M3c → qa_ready
    story = await _refresh(session, story)
    assert story.status_key == "qa_ready"

    # фикс: M3a больше не перезаводит ревизию отклонённой версии
    assert await recompute_story_mirroring(session, story) is None
    story = await _refresh(session, story)
    assert story.status_key == "qa_ready"

    # составитель зарегистрировал следующую версию — M3a открывается
    await create_version(
        session,
        story.code,
        actor,
        [{"heading": "Раздел 2", "items": [{"action": "Шаг 2", "expected": "Успех"}]}],
    )
    story = await _refresh(session, story)
    rule = await recompute_story_mirroring(session, story)
    story = await _refresh(session, story)
    assert rule == "M3a" and story.status_key == "psi_review"
