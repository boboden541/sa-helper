"""Петля «составитель ↔ редактор ПСИ» (AH-384, 26.12.2026).

v1–v3 отклонены редактором, а составитель отчитался «v3 утверждён»:
- редактор не видел вводную часть документа (правила, «Шаг 2б подготовки») —
  только пункты из чеклиста;
- checklist_sync kind=psi mode=set ревизора стёр 68 пунктов плана;
- составитель видел «План ПСИ актуален» и не видел отказа;
- капсула передачи бралась из обрыва ЧУЖОГО этапа / до успешного прогона.
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Checklist, ChecklistItem, Chronicle, PsiDocument, Task, User

from daemon.scheduler.handoff import last_interrupt_run_id
from daemon.scheduler.live_tools import default_checklist_kind, validate_report_factory
from tests.daemon.appeal_samples import APPEAL, DECISION
from tests.daemon.test_heartbeat_retry import _maker
from tests.daemon.test_report_tasks_create import _ready_story

SECTIONS = [
    {
        "heading": "Г1. Каркас",
        "items": [
            {"action": "Открыть доску (агент — после Шага 2б подготовки)", "expected": "Доска"},
            {"action": "Открыть карточку", "expected": "Карточка"},
        ],
    }
]
PREAMBLE = "## Подготовка\n\n**Шаг 2б. Распаузить клон.** Меню пилюли → «Возобновить»."


async def _registered_story(_test_db, tmp_path, status: str):
    """История со статусом status и зарегистрированной v1 (файл — в tmp_path)."""
    from usecase.story.psi import create_version

    agent_id, code = await _ready_story(_test_db, status=status)
    maker = _maker(_test_db)
    async with maker() as s:
        await s.execute(sa.text("TRUNCATE psi_document, task_artifact RESTART IDENTITY CASCADE"))
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        story.psi_path = str(tmp_path / "psi.md")
        await s.commit()
        agent = await s.get(User, agent_id)
        await create_version(s, code, agent, SECTIONS, PREAMBLE)
    return agent_id, code


async def _reject(_test_db, code, agent_id, note: str):
    from usecase.story.psi import set_manager_review

    async with _maker(_test_db)() as s:
        agent = await s.get(User, agent_id)
        await set_manager_review(s, code, agent, False, note)


async def test_editor_sees_preamble_and_full_document(_test_db, tmp_path):
    from usecase.task.context_bundle import build_context_md

    _agent, code = await _registered_story(_test_db, tmp_path, "psi_review")
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        ctx = await build_context_md(s, story)
    assert "Ревизия документа ПСИ" in ctx, "изолированный контекст ревизора"
    assert "Шаг 2б. Распаузить клон" in ctx, "вводная часть документа видна ревизору"
    assert "П.1 Открыть доску" in ctx
    assert "kind=reviewer" in ctx


async def test_editor_default_checklist_is_reviewer():
    assert default_checklist_kind("psi_review") == "reviewer"


async def test_psi_plan_not_overwritten_by_sync(_test_db, tmp_path):
    from usecase.journal.checklists import sync_checklist_items

    _agent, code = await _registered_story(_test_db, tmp_path, "psi_review")
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        for mode in ("set", "append"):
            try:
                await sync_checklist_items(
                    s, story, "psi", mode=mode, items=[{"text": "шаг ревизии"}]
                )
            except ValueError as err:
                assert "register_psi" in str(err)
            else:
                raise AssertionError(f"mode={mode} затёр план ПСИ")
        # отметка пункта плана — разрешена
        res = await sync_checklist_items(
            s, story, "psi", mode="update", items=[{"position": 1, "status": "done"}]
        )
        assert res["total"] == 2
        texts = [i["text"] for i in res["items"] if i["kind"] == "item"]
        assert texts[0].startswith("Открыть доску")


async def test_composer_sees_rejection_with_full_note(_test_db, tmp_path):
    from usecase.task.context_bundle import build_context_md

    agent_id, code = await _registered_story(_test_db, tmp_path, "psi_review")
    long_note = "П.1: ссылка на Шаг 2б без раздела подготовки. " + "Подробно. " * 60
    await _reject(_test_db, code, agent_id, long_note)
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        story.status_key = "qa_ready"
        await s.commit()
        ctx = await build_context_md(s, story)
    assert "ПСИ v1 ОТКЛОНЁН" in ctx
    assert "зарегистрируй v2" in ctx
    assert long_note.strip()[-40:] in ctx, "причины целиком, не срез 300 знаков"


async def test_composer_success_rejected_until_new_version(_test_db, tmp_path):
    from usecase.story.psi import create_version

    agent_id, code = await _registered_story(_test_db, tmp_path, "psi_review")
    await _reject(_test_db, code, agent_id, "П.1: нет Шага 2б")
    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        story.status_key = "qa_ready"
        await s.commit()
        task_id = story.id
    validate = validate_report_factory(maker, task_id, agent_id, "qa_ready")
    report = {"status": "success", "summary_md": "v1 утверждён", "comments": ["готово"]}
    verdict = await validate(report)
    assert not verdict["ok"] and "register_psi" in verdict["error"]
    blocked = await validate(
        {
            **report,
            "status": "blocked",
            "blocked_reason": "нужен человек",
            "comments": [APPEAL],
            **DECISION,
        }
    )
    assert blocked["ok"], "blocked остаётся честным выходом"

    async with maker() as s:
        agent = await s.get(User, agent_id)
        await create_version(s, code, agent, SECTIONS, PREAMBLE)
    assert (await validate(report))["ok"], "новая версия снимает запрет"


async def test_rejection_ignored_off_composer_stage(_test_db, tmp_path):
    """На ревизии (psi_review) и на приёмке отказ не блокирует сдачу."""
    agent_id, code = await _registered_story(_test_db, tmp_path, "psi_review")
    await _reject(_test_db, code, agent_id, "П.1: нет Шага 2б")
    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        task_id = story.id
    validate = validate_report_factory(maker, task_id, agent_id, "psi_review")
    verdict = await validate({"status": "success", "summary_md": "ревизия", "comments": ["x"]})
    assert verdict["ok"]


async def _run(s, task_id, agent_id, status_key, outcome, reason, minutes_ago):
    await s.execute(
        sa.text(
            "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no, outcome, "
            "reason_code, started_at, finished_at) VALUES (gen_random_uuid(), :t, :a, :sk, 1, "
            ":o, :rc, now() - make_interval(mins => :m), now() - make_interval(mins => :m))"
        ),
        {
            "t": task_id,
            "a": agent_id,
            "sk": status_key,
            "o": outcome,
            "rc": reason,
            "m": minutes_ago,
        },
    )


async def test_handoff_only_from_last_run_of_same_stage(_test_db, tmp_path):
    agent_id, code = await _registered_story(_test_db, tmp_path, "qa_ready")
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        tid = str(story.id)
        await _run(s, tid, agent_id, "qa_ready", "interrupted", "handoff", 30)
        await s.commit()
        # обрыв составителя — продолжение для составителя
        assert await last_interrupt_run_id(s, tid, agent_id, "qa_ready") is not None
        # ревизор капсулу составителя не получает
        assert await last_interrupt_run_id(s, tid, agent_id, "psi_review") is None
        # успех после обрыва гасит старую капсулу
        await _run(s, tid, agent_id, "qa_ready", "success", "stale_status", 10)
        await s.commit()
        assert await last_interrupt_run_id(s, tid, agent_id, "qa_ready") is None


async def test_rejection_payload_keeps_full_note(_test_db, tmp_path):
    from repository.models import ChroniclePayload

    agent_id, code = await _registered_story(_test_db, tmp_path, "psi_review")
    note = "П.1: " + "x" * 1000
    await _reject(_test_db, code, agent_id, note)
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        body = (
            await s.execute(
                sa.select(ChroniclePayload.body)
                .join(Chronicle, Chronicle.payload_id == ChroniclePayload.id)
                .where(Chronicle.task_id == story.id)
            )
        ).scalar_one()
        chk = (
            await s.execute(
                sa.select(Checklist).where(Checklist.task_id == story.id, Checklist.kind == "psi")
            )
        ).scalar_one()
        items = (
            (await s.execute(sa.select(ChecklistItem).where(ChecklistItem.checklist_id == chk.id)))
            .scalars()
            .all()
        )
        versions = (
            (
                await s.execute(
                    sa.select(PsiDocument.version).where(PsiDocument.story_id == story.id)
                )
            )
            .scalars()
            .all()
        )
    assert body == note
    assert len([i for i in items if i.kind == "item"]) == 2 and versions == [1]
