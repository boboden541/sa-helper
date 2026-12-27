"""FNR-22 4.1.1 на стороне демона: checklist_updates отчёта и предпросмотр гейта."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import ChecklistItem, Chronicle, Task, User

from daemon.runner.agent_runner import RunReport
from daemon.runner.report_contract import parse_report
from daemon.scheduler.live_tools import validate_report_factory
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

BASE = {
    "status": "success",
    "summary_md": "итог",
    "comments": ["итог этапа"],
    "proposed_transition": {"to": "in_review", "reason": "готово"},
}


async def _with_checklist(_test_db, lines: str):
    from usecase.journal.checklists import put_checklist

    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        human = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        await put_checklist(s, human, task, "developer", lines)
        task_id = task.id
    return agent_id, task_id, maker


async def test_report_update_admitting_not_done_rejected_in_session(_test_db):
    agent_id, task_id, maker = await _with_checklist(_test_db, "+ код\n- e2e на стенде")
    validate = validate_report_factory(maker, task_id, agent_id, "in_progress")
    marker = {
        **BASE,
        "checklist_updates": [
            {
                "checklist_kind": "developer",
                "item_position": 1,
                "new_status": "done",
                "text": "e2e на стенде — следующий прогон",
            }
        ],
    }
    res = await validate(marker)
    assert res["ok"] is False and "not_done" in res["error"]
    no_reason = {
        **BASE,
        "checklist_updates": [
            {"checklist_kind": "developer", "item_position": 1, "new_status": "not_done"}
        ],
    }
    res = await validate(no_reason)
    assert res["ok"] is False and "reason" in res["error"]


async def test_not_done_item_stays_open_for_session_gate(_test_db):
    agent_id, task_id, maker = await _with_checklist(
        _test_db, "+ код\n? e2e — лимит ходов, не запускались"
    )
    validate = validate_report_factory(maker, task_id, agent_id, "in_progress")
    res = await validate(dict(BASE))
    assert res["ok"] is False and "№1: e2e" in res["error"]


async def test_apply_report_updates_normalizes_and_rejects(_test_db):
    _agent_id, task_id, maker = await _with_checklist(_test_db, "- e2e\n- стили")
    daemon = Daemon(maker, runner=None)
    report = RunReport(
        status="success",
        summary_md="ok",
        checklist_updates=[
            {
                "checklist_kind": "developer",
                "item_position": 0,
                "new_status": "deferred",
                "reason": "стенд не поднялся за прогон",
            },
            {"checklist_kind": "developer", "item_position": 1, "new_status": "closed"},
        ],
    )
    async with maker() as s:
        task = await s.get(Task, task_id)
        await daemon._apply_checklist_updates(s, task, report)
        await s.commit()
        rows = (
            await s.execute(
                sa.select(ChecklistItem.status, ChecklistItem.reason)
                .where(ChecklistItem.kind == "item")
                .order_by(ChecklistItem.position)
            )
        ).all()
        notes = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task_id)))
            .scalars()
            .all()
        )
    assert [tuple(r) for r in rows] == [
        ("not_done", "стенд не поднялся за прогон"),
        ("todo", None),
    ]
    assert any("не приняты" in n and "неактуален" in n for n in notes)


def test_soft_parse_keeps_not_done_and_reason():
    text = (
        '{"status": "success", "summary_md": "x", "checklist_updates": [{"checklist_kind": '
        '"developer", "item_position": 2, "new_status": "not_done", "reason": "нет стенда"}'
        "]  битый хвост"
    )
    report = parse_report(text)
    assert report is not None
    upd = report.checklist_updates[0]
    assert (upd["new_status"], upd.get("reason")) == ("not_done", "нет стенда")
