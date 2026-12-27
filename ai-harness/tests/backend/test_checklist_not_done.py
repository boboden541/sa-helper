"""FNR-22 4.1.1: статус пункта «Не выполнено» с причиной и честный «выполнено».

AH-390/AH-387: пункты «AC-1 e2e — СЛЕДУЮЩИЙ ПРОГОН» и «браузерная сверка передана
владельцу» стояли done — гейт считал их закрытыми, задачи ушли в «Готово».
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from repository.models import AppSetting, ChecklistItem, Task, User
from usecase.journal.checklist_rules import ChecklistRejected, marker_hit
from usecase.journal.checklists import parse_lines, put_checklist, sync_checklist_items
from usecase.task.create_task import CreateTaskInput, create_task
from usecase.task.transition import TransitionDenied, apply_transition

REASON = "лимит ходов: e2e не запускались"


async def _task(session, actor_id, status="in_progress") -> Task:
    actor = await session.get(User, actor_id)
    t = await create_task(
        session,
        actor,
        CreateTaskInput(
            project_mnemonic="AH",
            type_key="common_task",
            title="Честный чеклист",
            priority="high",
            author_tag="by_human",
        ),
    )
    await session.execute(sa.update(Task).where(Task.code == t.code).values(status_key=status))
    await session.commit()
    return (await session.execute(sa.select(Task).where(Task.code == t.code))).scalar_one()


async def _rollback(session, task: Task) -> Task:
    """Отказ оставляет сессию с незакоммиченным чеклистом: откат и свежая задача."""
    tid = task.id
    await session.rollback()
    return await session.get(Task, tid)


async def _agent(session) -> User:
    return (
        (await session.execute(sa.select(User).where(User.user_type == "agent"))).scalars().first()
    )


def test_parse_lines_reads_not_done_and_reason():
    items = parse_lines(
        "? Прогнать e2e — лимит ходов, не запускались\n"
        "x Старый пункт — заменён пунктом 3\n"
        "x готово\n"
        "- Шаг — с тире внутри"
    )
    assert items[0] == {
        "kind": "item",
        "level": None,
        "text": "Прогнать e2e",
        "status": "not_done",
        "reason": "лимит ходов, не запускались",
    }
    assert (items[1]["status"], items[1]["text"], items[1]["reason"]) == (
        "closed",
        "Старый пункт",
        "заменён пунктом 3",
    )
    assert (items[2]["text"], items[2]["reason"]) == ("готово", None)
    # у открытого пункта « — » — часть текста, а не причина
    assert (items[3]["text"], items[3]["reason"]) == ("Шаг — с тире внутри", None)


def test_marker_hit_respects_word_boundaries():
    markers = ("следующий прогон", "частично", "вне обязательного объёма")
    assert marker_hit("AC-1 e2e — СЛЕДУЮЩИЙ ПРОГОН", markers) == "следующий прогон"
    assert marker_hit("вне обязательного объема этого прогона", markers)
    assert marker_hit("Проверить частичное обновление", markers) is None


async def test_ac1_not_done_requires_reason_and_blocks_gate(session, actor_id):
    """AC-4.1.1.1: «отложено» без причины — отказ; с причиной — not_done, гейт
    отказывает и называет причину."""
    task = await _task(session, actor_id)
    with pytest.raises(ChecklistRejected, match="reason"):
        await sync_checklist_items(
            session, task, "developer", items=[{"text": "e2e", "status": "deferred"}]
        )
    task = await _rollback(session, task)
    res = await sync_checklist_items(
        session,
        task,
        "developer",
        items=[
            {"text": "реализация", "status": "done"},
            {"text": "e2e", "status": "deferred", "reason": REASON},
        ],
    )
    item = res["items"][1]
    assert (item["status"], item["reason"]) == ("not_done", REASON)
    assert res["done"] == 1
    actor = await session.get(User, actor_id)
    with pytest.raises(TransitionDenied) as exc:
        await apply_transition(session, actor, task.code, "in_review")
    assert "не закрыто 1" in exc.value.reason
    assert REASON in exc.value.reason


async def test_ac2_done_admitting_not_done_is_rejected(session, actor_id):
    """AC-4.1.1.2: воспроизведение AH-390 — done с «СЛЕДУЮЩИЙ ПРОГОН»."""
    task = await _task(session, actor_id, status="in_testing")
    with pytest.raises(ChecklistRejected, match="not_done"):
        await sync_checklist_items(
            session,
            task,
            "tester",
            items=[{"text": "AC-1 e2e: сортировка/фильтры — СЛЕДУЮЩИЙ ПРОГОН", "status": "done"}],
        )
    task = await _rollback(session, task)
    res = await sync_checklist_items(
        session, task, "tester", items=[{"text": "AC-1 e2e: сортировка", "status": "todo"}]
    )
    # done через update с признанием в reason — тоже отказ
    with pytest.raises(ChecklistRejected):
        await sync_checklist_items(
            session,
            task,
            "tester",
            mode="update",
            items=[{"position": 0, "status": "done", "reason": "передана владельцу"}],
        )
    await _rollback(session, task)
    assert res["items"][0]["status"] == "todo"


async def test_ac3_unknown_status_is_rejected_with_allowed_list(session, actor_id):
    """AC-4.1.1.3: неизвестный статус — отказ с перечнем, а не молчаливый todo."""
    task = await _task(session, actor_id)
    with pytest.raises(ChecklistRejected) as exc:
        await sync_checklist_items(
            session, task, "developer", items=[{"text": "шаг", "status": "maybe"}]
        )
    assert "not_done" in exc.value.message and "todo" in exc.value.message


async def test_closed_requires_reason_and_update_keeps_existing(session, actor_id):
    task = await _task(session, actor_id)
    with pytest.raises(ChecklistRejected, match="неактуален"):
        await sync_checklist_items(
            session, task, "developer", items=[{"text": "шаг", "status": "closed"}]
        )
    task = await _rollback(session, task)
    await sync_checklist_items(
        session,
        task,
        "developer",
        items=[{"text": "шаг", "status": "not_done", "reason": REASON}],
    )
    # смена текста без статуса сохраняет причину; выход из not_done снимает её
    res = await sync_checklist_items(
        session, task, "developer", mode="update", items=[{"position": 0, "new_text": "шаг 2"}]
    )
    assert (res["items"][0]["text"], res["items"][0]["reason"]) == ("шаг 2", REASON)
    res = await sync_checklist_items(
        session, task, "developer", mode="update", items=[{"position": 0, "status": "done"}]
    )
    assert (res["items"][0]["status"], res["items"][0]["reason"]) == ("done", None)


async def test_put_checklist_human_free_agent_checked(session, actor_id):
    """Человек правит свободно (`?` без причины допустим); агент — по правилам."""
    task = await _task(session, actor_id)
    human = await session.get(User, actor_id)
    await put_checklist(session, human, task, "developer", f"? e2e — {REASON}\n? без причины")
    rows = (
        await session.execute(
            sa.select(ChecklistItem.status, ChecklistItem.reason).order_by(ChecklistItem.position)
        )
    ).all()
    assert [tuple(r) for r in rows] == [("not_done", REASON), ("not_done", None)]
    agent = await _agent(session)
    with pytest.raises(ChecklistRejected):
        await put_checklist(session, agent, task, "developer", "+ сверка — следующий прогон")


async def test_markers_come_from_app_setting(session, actor_id):
    task = await _task(session, actor_id)
    session.add(AppSetting(key="checklist.deferral_markers", value='["потом доделаю"]'))
    await session.commit()
    try:
        with pytest.raises(ChecklistRejected, match="потом доделаю"):
            await sync_checklist_items(
                session,
                task,
                "developer",
                items=[{"text": "стили — потом доделаю", "status": "done"}],
            )
        task = await _rollback(session, task)
        # дефолтный маркер больше не действует — список заменён настройкой
        res = await sync_checklist_items(
            session,
            task,
            "developer",
            items=[{"text": "e2e — следующий прогон", "status": "done"}],
        )
        assert res["done"] == 1
    finally:
        await session.rollback()
        await session.execute(
            sa.delete(AppSetting).where(AppSetting.key == "checklist.deferral_markers")
        )
        await session.commit()


async def test_ac5_api_returns_reason_and_tolerates_history(client, session, actor_id):
    """AC-4.1.1.5: исторические пункты без причины отдаются как есть; reason в ответе."""
    task = await _task(session, actor_id)
    human = await session.get(User, actor_id)
    await put_checklist(session, human, task, "developer", f"x готово\n? e2e — {REASON}")
    r = await client.get(f"/api/v1/tasks/{task.code}/checklists/developer")
    assert r.status_code == 200
    items = r.json()["items"]
    assert [(i["status"], i["reason"]) for i in items] == [("closed", None), ("not_done", REASON)]


async def test_marker_scan_only_text_supplied_by_agent(session, actor_id):
    """Формулировка шага, написанная планировщиком, — не признание исполнителя."""
    task = await _task(session, actor_id)
    human = await session.get(User, actor_id)
    await put_checklist(session, human, task, "developer", "- Сохранять частично заполненную форму")
    res = await sync_checklist_items(
        session, task, "developer", mode="update", items=[{"position": 0, "status": "done"}]
    )
    assert res["items"][0]["status"] == "done"
    # тот же маркер, присланный агентом в новом тексте, — отказ
    with pytest.raises(ChecklistRejected):
        await sync_checklist_items(
            session,
            task,
            "developer",
            mode="update",
            items=[{"position": 0, "status": "done", "new_text": "форма — проверена частично"}],
        )
