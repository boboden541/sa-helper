"""AH-488, 29.12.2026: исполнитель нашёл дефекты в проверках приёмки и спросил
человека; ответ «завести задачу приёмки» выполнить было нечем (create_tasks —
только у истории), самоблок агента снимал AUTO_UNBLOCK, а вместе с ним
переход снимал уведомление о вопросе — человек вопроса не увидел."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import (
    Notification,
    Tag,
    Task,
    TaskQuestion,
    TaskRelation,
    TaskTag,
    User,
)

from daemon.runner import agent_runner as ar
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_conveyor_autonomy import FULL_SPEC
from tests.daemon.test_fnr22_story_children import _fresh, _mk


async def _request_cb(maker, code, agent_id):
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        return Daemon(maker, runner=None)._create_tasks_factory(
            task, agent_id, {"daemon.task_spec_check": "strict"}
        )


async def _agent_id(s) -> object:
    return (await s.execute(sa.select(User.id).where(User.name == "Разработчик"))).scalar_one()


async def _tags(s, task_id) -> set[str]:
    rows = await s.execute(
        sa.select(Tag.label)
        .join(TaskTag, TaskTag.tag_id == Tag.id)
        .where(TaskTag.task_id == task_id)
    )
    return set(rows.scalars())


async def test_story_child_files_acceptance_request_and_waits_for_it(_test_db):
    maker = await _fresh(_test_db)
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress")
        await _mk(s, "AH-2", "common_task", "in_progress", story=story)
        agent_id = await _agent_id(s)
        await s.execute(sa.text("UPDATE project SET next_number = 10 WHERE mnemonic = 'AH'"))
        await s.commit()
    cb = await _request_cb(maker, "AH-2", agent_id)
    item = {
        "title": "Исправить проверки приёмки входа и Eve",
        "description_md": FULL_SPEC,
        "tags": ["acceptance", "ui"],
    }
    result = await cb([item])
    assert result["failed"] == [] and len(result["created"]) == 1, result
    code = result["created"][0]["code"]
    async with maker() as s:
        child = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        requester = (await s.execute(sa.select(Task).where(Task.code == "AH-2"))).scalar_one()
        assert child.story_id == requester.story_id
        assert child.file_scope == [".harness/acceptance/AH-1/**"]
        assert child.status_key == "todo", "заявка стартует без модерации человека"
        assert "acceptance" in await _tags(s, child.id)
        assert "Заявка от AH-2" in child.description_md
        wait = (
            await s.execute(
                sa.select(TaskRelation.kind).where(
                    TaskRelation.from_task == requester.id, TaskRelation.to_task == child.id
                )
            )
        ).scalar_one()
        assert wait == "blocked_by", "заявитель ждёт исправления проверок"
    # повторная заявка дописывается в открытую задачу приёмки, а не плодит новую
    again = await cb([{**item, "title": "Ещё один дефект сценария паузы"}])
    assert again["created"] == [] and again["linked"] == code


async def test_story_child_cannot_create_other_tasks(_test_db):
    maker = await _fresh(_test_db)
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress")
        await _mk(s, "AH-2", "common_task", "in_progress", story=story)
        agent_id = await _agent_id(s)
        await s.execute(sa.text("UPDATE project SET next_number = 10 WHERE mnemonic = 'AH'"))
        await s.commit()
    cb = await _request_cb(maker, "AH-2", agent_id)
    item = {"title": "Новая фича", "description_md": FULL_SPEC, "tags": ["ui"]}
    # 30.12: ребёнок заводит связанную задачу (не заявку на проверки) и ждёт её
    out = await cb([item])
    assert [c["title"] for c in out["created"]] == ["Новая фича"] and out["failed"] == []
    async with maker() as s:
        linked = (
            (
                await s.execute(
                    sa.text(
                        "SELECT t.code FROM task_relation r JOIN task f ON f.id = r.from_task "
                        "JOIN task t ON t.id = r.to_task "
                        "WHERE f.code = 'AH-2' AND r.kind = 'blocked_by'"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert linked == [out["created"][0]["code"]]


async def test_agent_self_block_is_not_lifted_by_closed_links(_test_db):
    """Самоблок агента «нужен человек» (AGENT_REPORT) — не блок по связям."""
    maker = await _fresh(_test_db)
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress")
        done = await _mk(s, "AH-2", "common_task", "done", story=story)
        me = await _mk(s, "AH-3", "common_task", "blocked", story=story)
        me.blocked_rule, me.blocked_reason = "AGENT_REPORT", "нужен ответ человека"
        s.add(TaskRelation(from_task=me.id, to_task=done.id, kind="blocked_by"))
        await s.commit()
        await Daemon(maker, runner=None)._tick_unblock(s)
        await s.refresh(me)
        assert me.status_key == "blocked" and me.blocked_rule == "AGENT_REPORT"


async def _agent_blocks(maker, code: str, *, question: bool) -> Task:
    async with maker() as s:
        me = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        if question:
            s.add(TaskQuestion(task_id=me.id, kind="question", question="Как?", status="open"))
            await s.flush()
        agent = await s.get(User, await _agent_id(s))
        report = ar.RunReport(status="blocked", summary_md="Жду AH-2", blocked_reason="Жду AH-2")
        await Daemon(maker, runner=None)._apply_report(s, me, agent, report, {})
    async with maker() as s:
        return (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()


async def _story_with_open_link(maker) -> None:
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress")
        fix = await _mk(s, "AH-2", "common_task", "in_progress", story=story)
        me = await _mk(s, "AH-3", "common_task", "in_progress", story=story)
        s.add(TaskRelation(from_task=me.id, to_task=fix.id, kind="blocked_by"))
        await s.commit()


async def test_agent_waiting_for_open_link_resumes_when_link_closes(_test_db):
    maker = await _fresh(_test_db)
    await _story_with_open_link(maker)
    me = await _agent_blocks(maker, "AH-3", question=False)
    assert me.status_key == "blocked" and me.blocked_rule == "LINKS"
    async with maker() as s:
        await s.execute(sa.update(Task).where(Task.code == "AH-2").values(status_key="done"))
        await s.commit()
        await Daemon(maker, runner=None)._tick_unblock(s)
    async with maker() as s:
        me = (await s.execute(sa.select(Task).where(Task.code == "AH-3"))).scalar_one()
        assert me.status_key != "blocked", "закрытие связи вернуло ждавшего агента в работу"


async def test_agent_with_open_question_waits_for_human_even_with_open_link(_test_db):
    maker = await _fresh(_test_db)
    await _story_with_open_link(maker)
    me = await _agent_blocks(maker, "AH-3", question=True)
    assert me.blocked_rule == "AGENT_REPORT"


async def test_question_notification_survives_transitions_until_answered(_test_db):
    from usecase.journal.notifications import on_transition, raise_event

    maker = await _fresh(_test_db)
    async with maker() as s:
        task = await _mk(s, "AH-1", "common_task", "in_progress")
        s.add(TaskQuestion(task_id=task.id, kind="question", question="Как чинить?", status="open"))
        await raise_event(s, "AH-1", "agent_question", "Агент ждёт ответа человека: Как чинить?")
        await s.commit()
        await on_transition(s, task, "blocked")
        await on_transition(s, task, "in_progress")
        await s.commit()
        open_keys = set(
            (
                await s.execute(
                    sa.select(Notification.event_key).where(
                        Notification.code == "AH-1", Notification.resolved_at.is_(None)
                    )
                )
            ).scalars()
        )
        assert "agent_question" in open_keys, "вопрос не снят переходами"
        await s.execute(sa.update(TaskQuestion).values(status="answered", answer="так"))
        await s.commit()
        await on_transition(s, task, "in_review")
        await s.commit()
        still = (
            await s.execute(
                sa.select(sa.func.count())
                .select_from(Notification)
                .where(
                    Notification.event_key == "agent_question", Notification.resolved_at.is_(None)
                )
            )
        ).scalar_one()
        assert still == 0, "отвеченный вопрос снимается обычным образом"
