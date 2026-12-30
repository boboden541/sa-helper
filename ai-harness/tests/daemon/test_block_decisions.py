"""Решение по остановке (0040), решение владельца 30.12.

AH-490 и AH-498: на карточке был текст блока, но не было ни вариантов, ни
способа вернуть задачу в работу; ответ на вопрос заблокированной задачи её не
возвращал. Теперь блок, который снимает человек, несёт решение с вариантами,
последствиями и рекомендацией, выбор исполняет система, ручная блокировка
требует вариантов, «Ждут вас» собирает всё, где нужен человек."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import (
    Checklist,
    ChecklistItem,
    Chronicle,
    Task,
    TaskComment,
    TaskQuestion,
    User,
)
from sqlalchemy.ext.asyncio import async_sessionmaker
from usecase.task.decision import (
    answer_decision,
    choice_decision,
    merge_guard_decision,
    system_decision,
)
from usecase.task.transition import apply_blocked, apply_transition

from tests.daemon.appeal_samples import APPEAL
from tests.daemon.test_human_appeals import _blocked, _validator
from tests.daemon.test_wave2_flow_resume_contract import _mk_task


async def _task(session, code: str, status: str = "in_progress") -> Task:
    task = await _mk_task(session, code, status=status)
    chk = Checklist(task_id=task.id, kind="developer")
    session.add(chk)
    await session.flush()
    session.add(
        ChecklistItem(checklist_id=chk.id, position=0, kind="item", text="шаг", status="done")
    )
    await session.commit()
    return task


async def _human(session) -> User:
    return (await session.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()


async def _questions(session, task_id, kind: str = "decision") -> list[TaskQuestion]:
    return list(
        (
            await session.execute(
                sa.select(TaskQuestion)
                .where(TaskQuestion.task_id == task_id, TaskQuestion.kind == kind)
                .order_by(TaskQuestion.created_at)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )


async def _fresh(session, code: str) -> Task:
    return (
        await session.execute(
            sa.select(Task).where(Task.code == code).execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _block(session, task: Task, rule: str, reason: str = "Агент застрял.", **kw) -> None:
    await apply_blocked(session, task, None, reason, subject_kind="auto", rule_code=rule, **kw)
    await session.commit()


# --- каталог вариантов системы ----------------------------------------------------


def test_catalog_offers_choice_with_recommendation():
    stall = system_decision("NO_PROGRESS", "застрял")
    assert stall.recommended == 0 and "**Что случилось.** застрял" in stall.question
    assert len(system_decision("NO_PROGRESS", "r", story_child=True).options) == 2
    assert [o.label for o in system_decision("LOOP_WATCHDOG", "r").options] == [
        "Уточнить постановку и вернуть в работу",
        "Прав проверяющий",
        "Прав исполнитель",
    ]
    assert len(system_decision("RESEARCH", "r").options) == 2
    assert all(o.effect for o in system_decision("CHECK_FAIL", "r").options)
    assert system_decision("НЕИЗВЕСТНОЕ", "r").options[0].label == "Вернуть в работу с уточнением"


def test_choice_effects_come_from_appeal_options_section():
    appeal = (
        "**Что случилось.** Тесты противоречат прототипу. **Варианты.** 1. Вернуть тесты — "
        "экран остаётся как в прототипе. 2. Подогнать экран — разойдётся с прототипом. "
        "**Рекомендую.** 1."
    )
    d = choice_decision(appeal, ["Вернуть тесты", "Подогнать экран"], "1")
    assert [o.effect for o in d.options] == [
        "экран остаётся как в прототипе",
        "разойдётся с прототипом",
    ]
    assert [o.effect for o in choice_decision("без разделов", ["А", "Б"], None).options] == ["", ""]


def test_choice_decision_resolves_recommended_by_number_or_text():
    assert choice_decision("q", ["А", "Б"], "2").recommended == 1
    assert choice_decision("q", ["Вернуть тесты", "Снять"], "Вернуть").recommended == 0
    assert choice_decision("q", ["А", "Б"], None).recommended is None


# --- блок системы → решение → возврат туда, где остановили --------------------------


async def test_system_block_opens_decision_and_choice_returns_to_stage(session):
    task = await _task(session, "AH-9301")
    await _block(session, task, "NO_PROGRESS")
    task = await _fresh(session, "AH-9301")
    assert task.status_key == "blocked" and task.blocked_from == "in_progress"
    (q,) = await _questions(session, task.id)
    assert q.status == "open" and q.recommended == 0 and q.expires_at is None
    assert q.choices[0] == "Вернуть в работу с уточнением" and q.options[0]["effect"]

    out = await answer_decision(
        session, await _human(session), task, q, choice=0, text="Опирайся на прототип"
    )
    await session.commit()
    assert out == {"applied": True, "status": "in_progress"}
    task = await _fresh(session, "AH-9301")
    assert task.status_key == "in_progress" and task.blocked_from is None
    (q,) = await _questions(session, task.id)
    assert q.status == "answered" and q.answer.endswith("— Опирайся на прототип")
    body = (
        await session.execute(sa.select(TaskComment.body).where(TaskComment.task_id == task.id))
    ).scalar_one()
    assert "Решение по остановке: «Вернуть в работу с уточнением»" in body
    assert "Опирайся на прототип" in body


async def test_links_block_needs_no_decision(session):
    task = await _task(session, "AH-9302")
    await _block(session, task, "LINKS", "Ждёт вливания соседней задачи.")
    assert await _questions(session, task.id) == []


async def test_leaving_block_any_way_cancels_decision(session):
    task = await _task(session, "AH-9303")
    await _block(session, task, "CHECK_FAIL")
    await apply_transition(session, await _human(session), "AH-9303", "in_progress", comment="сам")
    (q,) = await _questions(session, task.id)
    assert q.status == "cancelled"


async def test_reblock_replaces_previous_decision(session):
    task = await _task(session, "AH-9304")
    await _block(session, task, "NO_PROGRESS")
    task = await _fresh(session, "AH-9304")
    await _block(session, task, "RUN_LIMIT", "Лимит прогонов.")
    statuses = [q.status for q in await _questions(session, task.id)]
    assert statuses == ["cancelled", "open"]


async def test_exhausted_and_deny_blocks_get_decisions(session, actor_id):
    from usecase.task.transition import TransitionDenied

    task = await _task(session, "AH-9305", status="todo")
    agent = (await session.execute(sa.select(User).where(User.name == "system"))).scalar_one()
    for _ in range(2):
        try:
            await apply_transition(session, agent, "AH-9305", "in_progress")
        except TransitionDenied:
            pass
    task = await _fresh(session, "AH-9305")
    assert task.blocked_rule == "DENY" and task.blocked_from == "todo"
    (q,) = await _questions(session, task.id)
    assert q.choices == ["Вернуть в работу"]


# --- защита ветки: повторная остановка спрашивает человека ---------------------------


async def test_supersede_choice_adds_line_without_new_reference(session):
    from infrastructure.git.merge_guard import superseded_siblings

    task = await _task(session, "AH-9306", status="in_testing")
    ref_before = task.ref_version
    reason = "Вливание снова остановлено."
    await _block(
        session,
        task,
        "MERGE_GUARD",
        reason,
        decision=merge_guard_decision(reason, ["AH-388", "AH-494"]),
    )
    task = await _fresh(session, "AH-9306")
    (q,) = await _questions(session, task.id)
    assert q.recommended is None and "Как выбрать" in q.question
    out = await answer_decision(session, await _human(session), task, q, choice=0, text="")
    await session.commit()
    task = await _fresh(session, "AH-9306")
    assert out["applied"] and task.status_key == "in_testing"
    assert superseded_siblings(task.description_md) == {"AH-388", "AH-494"}
    assert task.ref_version == ref_before, "служебная строка не делает план устаревшим"


async def test_restore_choice_goes_back_to_developer(session):
    task = await _task(session, "AH-9307", status="in_testing")
    reason = "Вливание снова остановлено."
    await _block(
        session, task, "MERGE_GUARD", reason, decision=merge_guard_decision(reason, ["AH-388"])
    )
    task = await _fresh(session, "AH-9307")
    (q,) = await _questions(session, task.id)
    out = await answer_decision(session, await _human(session), task, q, choice=1, text="")
    await session.commit()
    assert out["status"] == "in_progress"
    assert (await _fresh(session, "AH-9307")).status_key == "in_progress"


async def test_repeated_sibling_loss_blocks_with_supersede_question(_test_db, session):
    from infrastructure.git.merge_guard import SiblingFileLoss

    from daemon.scheduler.scheduler import Daemon

    task = await _task(session, "AH-9308", status="in_testing")
    loss = [SiblingFileLoss(sibling="AH-388", path="CreateDialog.tsx", lines=75, sample=["x"])]
    daemon = Daemon(async_sessionmaker(_test_db, expire_on_commit=False), runner=None)
    assert not await daemon._sibling_loss_repeats(session, task, loss)
    session.add(
        Chronicle(
            task_id=task.id,
            event_type="agent",
            author_kind="auto",
            rule_code="MERGE_GUARD",
            message="Вливание остановлено: задача удаляет сданную работу соседних задач (AH-388)",
        )
    )
    await session.commit()
    assert await daemon._sibling_loss_repeats(session, task, loss)
    await daemon._return_on_conflict(session, task, ["CreateDialog.tsx"], loss)
    task = await _fresh(session, "AH-9308")
    assert task.status_key == "blocked" and task.blocked_rule == "MERGE_GUARD"
    assert task.blocked_from == "in_testing"
    (q,) = await _questions(session, task.id)
    assert q.choices == ["Задача заменяет эту работу", "Вернуть удалённое"]


# --- API: ответ, «Снять блокировку», ручная блокировка, «Ждут вас» -------------------


async def test_card_shows_decision_and_answer_by_number_resumes(client, session):
    task = await _task(session, "AH-9310")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    await apply_blocked(
        session,
        task,
        dev,
        "Тесты противоречат прототипу — нужно решение.",
        subject_kind="agent",
        rule_code="AGENT_REPORT",
        decision=choice_decision(APPEAL, ["Вернуть тесты автору", "Оставить как есть"], "1"),
    )
    await session.commit()
    card = (await client.get("/api/v1/tasks/AH-9310")).json()
    assert card["blockedRule"] == "AGENT_REPORT" and card["blockedFrom"] == "in_progress"
    (q,) = [x for x in card["questions"] if x["kind"] == "decision"]
    assert q["recommended"] == 0 and q["options"][0]["label"] == "Вернуть тесты автору"
    r = await client.post(
        f"/api/v1/tasks/AH-9310/questions/{q['id']}/answer", json={"choice": 0, "answer": ""}
    )
    assert r.status_code == 200, r.text
    assert r.json()["resumed"] is True and r.json()["status"] == "in_progress"
    assert (await _fresh(session, "AH-9310")).status_key == "in_progress"


async def test_plain_question_answer_on_agent_block_resumes(client, session):
    task = await _task(session, "AH-9311")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    await apply_blocked(
        session, task, dev, "Нужен ответ.", subject_kind="agent", rule_code="AGENT_REPORT"
    )
    q = TaskQuestion(task_id=task.id, question="Скрывать закрытые?", status="open")
    session.add(q)
    await session.commit()
    r = await client.post(
        f"/api/v1/tasks/AH-9311/questions/{q.id}/answer", json={"answer": "Как в прототипе"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["resumed"] is True
    assert (await _fresh(session, "AH-9311")).status_key == "in_progress"


async def test_resume_button_returns_to_stage_or_forces(client, session):
    task = await _task(session, "AH-9312")
    await _block(session, task, "CHECK_FAIL")
    r = await client.post("/api/v1/tasks/AH-9312/resume", json={"comment": "Проверка исправлена"})
    assert r.json() == {"applied": True, "reason": None, "status": "in_progress"}
    task = await _fresh(session, "AH-9312")
    assert task.status_key == "in_progress"

    other = await _task(session, "AH-9313", status="todo")  # ребра «Заблокировано → К работе» нет
    await _block(session, other, "AUTO_BLOCK", "Некому взять.")
    r = await client.post("/api/v1/tasks/AH-9313/resume", json={"comment": ""})
    assert r.json()["applied"] is True and r.json()["status"] == "todo"
    assert (await _fresh(session, "AH-9313")).status_key == "todo"


async def test_manual_block_requires_question_and_choices(client, session):
    await _task(session, "AH-9314")
    r = await client.post(
        "/api/v1/tasks/AH-9314/force", json={"to": "blocked", "reason": "Жду решения"}
    )
    assert r.status_code == 400 and "минимум два варианта" in r.json()["message"]
    r = await client.post(
        "/api/v1/tasks/AH-9314/force",
        json={
            "to": "blocked",
            "reason": "Нужно решить, какой порт у стенда.",
            "choices": ["Порт 8080", "Порт 8088"],
            "recommended": 2,
        },
    )
    assert r.status_code == 200, r.text
    task = await _fresh(session, "AH-9314")
    assert task.blocked_rule == "MANUAL" and task.blocked_from == "in_progress"
    (q,) = await _questions(session, task.id)
    assert q.choices == ["Порт 8080", "Порт 8088"] and q.recommended == 1


async def test_waiting_lists_what_needs_a_human(client, session):
    stuck = await _task(session, "AH-9315")
    await _block(session, stuck, "NO_PROGRESS", "Агент застрял на правках.")
    waits = await _task(session, "AH-9316")
    await _block(session, waits, "LINKS", "Ждёт соседа.")
    asks = await _task(session, "AH-9317")
    closed = await _task(session, "AH-9318", status="done")
    for t in (asks, closed):
        session.add(TaskQuestion(task_id=t.id, question="Какой порог?", status="open"))
    await session.commit()
    items = (await client.get("/api/v1/waiting")).json()["items"]
    assert {i["code"]: i["kind"] for i in items} == {"AH-9315": "decision", "AH-9317": "question"}
    assert next(i for i in items if i["code"] == "AH-9315")["line"] == "Агент застрял на правках."


# --- агент: блок — это решение с вариантами ------------------------------------------


async def test_agent_block_needs_choices_unless_waiting_for_links(session):
    _task_row, validate = await _validator(session, "AH-9320")
    no_choices = {k: v for k, v in _blocked(APPEAL).items() if k not in ("choices", "recommended")}
    verdict = await validate(no_choices)
    assert verdict["ok"] is False and "choices" in verdict["error"]
    other = await _mk_task(session, "AH-9321", status="in_progress")
    waiting = {**no_choices, "relations_updates": [{"task_code": other.code, "kind": "blocked_by"}]}
    assert (await validate(waiting))["ok"] is True


async def test_answered_question_reaches_agent_context(session):
    import datetime as dt

    from usecase.task.context_bundle import build_context_md

    task = await _task(session, "AH-9322")
    session.add(
        TaskQuestion(
            task_id=task.id,
            question="Скрывать закрытые задачи?",
            status="answered",
            answer="Да, как в прототипе",
            answered_at=dt.datetime.now(dt.timezone.utc),
        )
    )
    await session.commit()
    md = await build_context_md(session, await _fresh(session, "AH-9322"))
    assert "ОТВЕТ ЧЕЛОВЕКА: Да, как в прототипе" in md


def test_agent_report_becomes_decision_only_with_choices():
    from daemon.runner.report_contract import RunReport
    from daemon.scheduler.appeal_check import agent_decision

    report = RunReport(
        status="blocked",
        comments=[APPEAL],
        choices=["Выдать доступ", "Проверять без стенда"],
        recommended="2",
    )
    d = agent_decision(report, "Нет доступа к стенду.")
    assert d.question == APPEAL and d.recommended == 1
    assert [o.label for o in d.options] == ["Выдать доступ", "Проверять без стенда"]
    assert agent_decision(RunReport(status="blocked", comments=[APPEAL]), "r") is None


async def test_check_fail_fix_goes_to_developer_not_back_to_testing(session):
    task = await _task(session, "AH-9330", status="in_testing")
    await _block(session, task, "CHECK_FAIL", "Проверки не пройдены 3 раза подряд.")
    task = await _fresh(session, "AH-9330")
    (q,) = await _questions(session, task.id)
    out = await answer_decision(session, await _human(session), task, q, choice=0, text="")
    await session.commit()
    assert out == {"applied": True, "status": "in_progress"}
    assert (await _fresh(session, "AH-9330")).status_key == "in_progress"


async def test_option_target_missing_in_flow_falls_back_to_stopped_stage(session):
    from usecase.task.decision import Decision, Option, open_decision

    task = await _task(session, "AH-9331", status="in_testing")
    await _block(session, task, "LINKS", "Ждёт соседа.")
    task = await _fresh(session, "AH-9331")
    task.blocked_rule = "MANUAL"
    await open_decision(
        session, task, Decision("Куда?", [Option("Вперёд", to="нет_такого_этапа"), Option("Б")])
    )
    await session.commit()
    (q,) = await _questions(session, task.id)
    out = await answer_decision(session, await _human(session), task, q, choice=0, text="")
    await session.commit()
    assert out == {"applied": True, "status": "in_testing"}
