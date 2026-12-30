"""Изыскание без блокировок (решение владельца 30.12).

AH-490: два прогона разбора сверки с планом в заметках — сторож застоя видел
«ничего не изменилось» и звал человека; на следующий день агент сам встал в блок
из-за лимита ходов. Пять частей: заметки — прогресс; затянувшееся изыскание —
поручение агенту, а не блок; связанные задачи от ребёнка истории с итогом в
контексте ждущей; блок не по делу отклоняется; настройки проверок проекта
защищены от агентов."""

from __future__ import annotations

from types import SimpleNamespace

import sqlalchemy as sa
from repository.models import Chronicle, Task, TaskQuestion, TaskRelation, User
from sqlalchemy.ext.asyncio import async_sessionmaker
from usecase.task.research_context import awaited_results_md, research_directive_md

from daemon.runner.path_guard import command_denial_reason, guard_config, path_denial_reason
from daemon.scheduler.live_tools import validate_report_factory
from daemon.scheduler.research import dossier_fingerprint
from daemon.scheduler.scheduler import Daemon
from tests.daemon.appeal_samples import APPEAL, DECISION
from tests.daemon.test_acceptance_request import _agent_id, _request_cb
from tests.daemon.test_conveyor_autonomy import FULL_SPEC
from tests.daemon.test_fnr22_story_children import _fresh, _mk
from tests.daemon.test_wave2_flow_resume_contract import _mk_task

# --- 1. заметки досье — прогресс -------------------------------------------------


def _report(**kw):
    base = dict(
        checklist_updates=[],
        artifact_md=None,
        relations_updates=[],
        status="success",
        proposed_transition=None,
        outcome_code=None,
    )
    return SimpleNamespace(**{**base, **kw})


def _task():
    return SimpleNamespace(
        stall_count=0, notes_streak=0, progress_fingerprint="code-1", notes_fingerprint=None
    )


async def test_notes_change_is_progress_and_counts_research_streak():
    daemon = Daemon(None, runner=None)
    task = _task()
    assert await daemon._record_stall(None, task, "code-1", _report(), [], "notes-1") is False
    assert (task.stall_count, task.notes_streak) == (0, 1)
    assert await daemon._record_stall(None, task, "code-1", _report(), [], "notes-2") is False
    assert task.notes_streak == 2, "второй прогон «только заметки»"
    assert await daemon._record_stall(None, task, "code-2", _report(), [], "notes-3") is False
    assert task.notes_streak == 0, "правка кода — работа, счёт изыскания с нуля"


async def test_report_only_is_research_and_nothing_is_stall():
    daemon = Daemon(None, runner=None)
    task = _task()
    await daemon._record_stall(None, task, "code-1", _report(artifact_md="отчёт"), [], None)
    assert (task.stall_count, task.notes_streak) == (0, 1)
    await daemon._record_stall(
        None, task, "code-1", _report(checklist_updates=[{"x": 1}]), [], None
    )
    assert task.notes_streak == 0, "чеклист сдвинулся — это работа"
    assert await daemon._record_stall(None, task, "code-1", _report(), [], None) is True
    assert task.stall_count == 1, "не изменилось ничего — застой"


async def test_dossier_fingerprint_tracks_notes(tmp_path):
    task = SimpleNamespace(code="AH-77", dossier_path=None)
    assert await dossier_fingerprint(str(tmp_path), task) is None
    notes = tmp_path / ".harness" / "plans" / "AH-77"
    notes.mkdir(parents=True)
    (notes / "findings.md").write_text("план", encoding="utf-8")
    first = await dossier_fingerprint(str(tmp_path), task)
    (notes / "findings.md").write_text("план, дополненный", encoding="utf-8")
    assert first and first != await dossier_fingerprint(str(tmp_path), task)


# --- 2. затянувшееся изыскание: поручение агенту, затем блок ----------------------


async def test_directive_appears_from_threshold(session):
    task = await _mk_task(session, "AH-9201", status="in_progress")
    task.notes_streak = 2
    assert await research_directive_md(session, task) is None
    task.notes_streak = 3
    directive = await research_directive_md(session, task)
    assert directive and "Изыскание затянулось" in directive and "create_tasks" in directive


async def test_research_streak_blocks_with_clear_reason(session):
    task = await _mk_task(session, "AH-9202", status="in_progress")
    task.notes_streak = 5
    await session.commit()
    daemon = Daemon(async_sessionmaker(session.bind, expire_on_commit=False), runner=None)
    assert await daemon._maybe_block_stalled(session, task, {}, commit=True) is True
    await session.refresh(task)
    assert task.status_key == "blocked" and task.blocked_rule == "NO_PROGRESS"
    assert "только изучает" in (task.blocked_reason or "")


# --- 3. связанные задачи и их итог в контексте ------------------------------------


async def _child_setup(_test_db):
    maker = await _fresh(_test_db)
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress")
        await _mk(s, "AH-2", "common_task", "in_progress", story=story)
        agent_id = await _agent_id(s)
        await s.execute(sa.text("UPDATE project SET next_number = 10 WHERE mnemonic = 'AH'"))
        await s.commit()
    return maker, await _request_cb(maker, "AH-2", agent_id)


def _item(title: str) -> dict:
    return {"title": title, "description_md": FULL_SPEC, "tags": ["ui"]}


async def test_child_creates_linked_tasks_up_to_cap(_test_db):
    maker, cb = await _child_setup(_test_db)
    first = await cb([_item("Изыскание: поведение списка"), _item("Разметка колонок доски")])
    assert len(first["created"]) == 2 and first["failed"] == []
    assert "вернётся в работу сама" in first["note"]
    third = await cb([_item("Ещё одно изыскание")])
    assert third["created"] == [] and "лимит связанных задач" in third["failed"][0]
    async with maker() as s:
        requester = (await s.execute(sa.select(Task).where(Task.code == "AH-2"))).scalar_one()
        targets = (
            await s.execute(
                sa.select(Task.code, Task.description_md, Task.story_id)
                .join(TaskRelation, TaskRelation.to_task == Task.id)
                .where(TaskRelation.from_task == requester.id, TaskRelation.kind == "blocked_by")
            )
        ).all()
    assert len(targets) == 2
    assert all(story == requester.story_id for _c, _d, story in targets)
    assert all("Связанная задача от AH-2" in desc for _c, desc, _s in targets)


async def test_awaited_results_reach_waiting_task(session):
    waiting = await _mk_task(session, "AH-9203", status="in_progress")
    done = await _mk_task(session, "AH-9204", status="done")
    session.add(TaskRelation(from_task=waiting.id, to_task=done.id, kind="blocked_by"))
    session.add(
        Chronicle(
            task_id=done.id,
            event_type="agent",
            author_kind="agent",
            message="Отчёт агента: список по умолчанию скрывает закрытые — как в прототипе",
        )
    )
    await session.commit()
    md = await awaited_results_md(session, waiting)
    assert md and "Итоги задач, которых ты ждал" in md and "AH-9204" in md
    assert "скрывает закрытые" in md and ".harness/plans/AH-9204" in md


# --- 4. блок не по делу отклоняется ------------------------------------------------


async def _validator(session, code):
    task = await _mk_task(session, code, status="in_progress")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    return task, validate_report_factory(maker, task.id, dev.id, "in_progress")


def _blocked(reason: str) -> dict:
    return {
        "status": "blocked",
        "summary_md": "стоп",
        "blocked_reason": reason,
        "comments": [APPEAL],
        **DECISION,
    }


async def test_turn_limit_is_not_a_block_reason(session):
    _task_row, validate = await _validator(session, "AH-9205")
    verdict = await validate(_blocked("Прогон оборвался лимитом ходов — нужен следующий прогон."))
    assert verdict["ok"] is False and "смена сессии происходит сама" in verdict["error"]


async def test_open_choice_question_means_continue_not_block(session):
    task, validate = await _validator(session, "AH-9206")
    session.add(
        TaskQuestion(
            task_id=task.id, question="?", choices=["Вариант 1", "Вариант 2"], status="open"
        )
    )
    await session.commit()
    verdict = await validate(_blocked("Нужно решение по поведению списка."))
    assert verdict["ok"] is False and "не звать и не ждать" in verdict["error"]


async def test_free_form_question_still_allows_block(session):
    task, validate = await _validator(session, "AH-9207")
    session.add(TaskQuestion(task_id=task.id, question="Нужен доступ к стенду", status="open"))
    await session.commit()
    assert (await validate(_blocked("Нет доступа к стенду — нужен доступ.")))["ok"] is True


# --- 5. настройки проверок проекта защищены ----------------------------------------

_WT = "/proj/.harness/worktrees/AH-5"
_CFG = guard_config("AH-5", "AH-1", is_acceptance_task=False, story_branch="story/AH-1-x")


def test_project_checks_protected_from_agents():
    for path in ("/proj/.harness/checks.json", ".harness/passport.json"):
        assert "только человек через PR" in path_denial_reason(path, _WT, _CFG)
    for cmd in (
        "sed -i s/a/b/ .harness/checks.json",
        "echo x > /proj/.harness/checks.json",
        "git checkout -- .harness/passport.json",
        "python3 -c \"open('.harness/checks.json','w').write('x')\"",
    ):
        assert command_denial_reason(cmd, _WT, _CFG), cmd
    assert command_denial_reason("cat .harness/checks.json", _WT, _CFG) == ""


def test_acceptance_catalogue_checks_unaffected_for_owner():
    owner = guard_config("AH-2", "AH-1", is_acceptance_task=True, story_branch="story/AH-1-x")
    assert path_denial_reason(".harness/acceptance/AH-1/checks.json", _WT, owner) == ""
