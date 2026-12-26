"""Документ передачи (СТ FNR_17 §4.3.3): приём отчёта остановленного прогона.

Прогон остановлен по запросу остановки (4.3.1 ставит task_run.stop_requested_at):
документ handoff_md сохраняется файлом .harness/handoffs/<код>.md и записью вида
handoff (лимит 20000 с обрезкой и пометкой), прогон закрывается «прерван» с кодом
handoff|paused, статус задачи и попытки НЕ меняются, чеклист применяется, переход —
нет. Без документа демон составляет запасной из фактов. Отчёт БЕЗ стоп-запроса —
по обычным правилам, ручной перехват — без документа.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from daemon.runner.agent_runner import FakeRunner, RunReport
from daemon.scheduler.scheduler import Daemon

# та же БД, что у контеста (TEST_DATABASE_URL): своё имя ломает прогон с
# переопределённым URL (хук демона использует собственную базу, 04.11.2026)
URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)
CFG = {"daemon.timeout_start_seconds": "5", "daemon.timeout_work_seconds": "10"}

HANDOFF_MD = "# Документ передачи\n\n## Сделано\n- разведка кода\n\n## Осталось\n- тесты\n"


async def _mk_task(eng, status_key: str = "qa_ready", title: str = "Handoff-документ"):
    """Задача на не-git статусе (без worktree) + агент; код и id возвращаются."""
    async with async_sessionmaker(eng)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_run_log, task_comment, chronicle, "
                "task_artifact, task_question, task_relation, checklist RESTART IDENTITY CASCADE"
            )
        )
        number = (
            await s.execute(
                sa.text(
                    "UPDATE project SET next_number = next_number + 1 "
                    "WHERE mnemonic='AH' RETURNING next_number"
                )
            )
        ).scalar_one()
        code = f"AH-{number - 1}"
        tid, agent = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, :c, tt.id, :t, '', :sk, fv.id, 'medium', u.id "
                    'FROM project p, task_type tt, flow_version fv, "user" u '
                    "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "AND u.name='Алексей' RETURNING id, "
                    "(SELECT id FROM \"user\" WHERE name='Тестировщик')"
                ),
                {"c": code, "t": title, "sk": status_key},
            )
        ).one()
        await s.commit()
    return code, str(agent), str(tid)


async def _set_project_path(eng, path: str | None) -> None:
    async with async_sessionmaker(eng)() as s:
        await s.execute(sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"), {"p": path})
        await s.commit()


async def _mk_run(eng, tid, agent, status_key: str = "qa_ready", stop: bool = False):
    """Прогон с опциональным стоп-запросом (ставит 4.3.1) и логом действий."""
    async with async_sessionmaker(eng)() as s:
        sets = "stop_requested_at = now()" if stop else ""
        run = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no) "
                    "VALUES (gen_random_uuid(), :t, :a, :sk, 1) RETURNING id"
                ),
                {"t": tid, "a": agent, "sk": status_key},
            )
        ).scalar_one()
        if sets:
            await s.execute(sa.text(f"UPDATE task_run SET {sets} WHERE id = :r"), {"r": run})
        await s.execute(
            sa.text(
                "INSERT INTO task_run_log (id, run_id, seq, kind, text) VALUES "
                "(gen_random_uuid(), :r, 1, 'tool', 'Edit report.py — правка блока'), "
                "(gen_random_uuid(), :r, 2, 'thinking', 'сверяю контракт отчёта')"
            ),
            {"r": run},
        )
        await s.commit()
    return str(run)


async def _one(eng, sql: str, params: dict | None = None):
    async with async_sessionmaker(eng)() as s:
        return (await s.execute(sa.text(sql), params or {})).one()


async def _all(eng, sql: str, params: dict | None = None):
    async with async_sessionmaker(eng)() as s:
        return (await s.execute(sa.text(sql), params or {})).all()


def _stopped_script(text: str = HANDOFF_MD, **report_kwargs):
    def script(req):
        return RunReport(
            status="success",
            summary_md="остановлен по запросу — есть документ передачи",
            handoff_md=text,
            proposed_transition={"to": "review_ready", "reason": "готово"},
            **report_kwargs,
        )

    return script


async def test_ac_4_3_3_1_handoff_file_and_record_close_run(_test_db, tmp_path):
    """AC-4.3.3.1: файл существует, запись v1 хранит тот же текст, прогон закрыт
    «прерван»/handoff, статус и попытки прежние, переход не выполнен; открытые
    вопросы прогона закрываются."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        run = await _mk_run(eng, tid, agent, stop=True)
        # открытый вопрос прогона — при закрытии прогона обязан быть отменён
        async with async_sessionmaker(eng)() as s:
            await s.execute(
                sa.text(
                    "INSERT INTO task_question (id, task_id, run_id, agent_id, kind, "
                    "question, status) VALUES (gen_random_uuid(), :t, :r, :a, 'question', "
                    "'какой порт использовать?', 'open')"
                ),
                {"t": tid, "r": run, "a": agent},
            )
            await s.commit()
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())
        daemon.runner = FakeRunner(script=_stopped_script())
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        doc_path = repo / ".harness" / "handoffs" / f"{code}.md"
        assert doc_path.is_file()
        assert doc_path.read_text(encoding="utf-8") == HANDOFF_MD
        ver, body = await _one(
            eng,
            "SELECT version, body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
            {"t": tid},
        )
        assert ver == 1 and body == HANDOFF_MD
        outcome, reason, finished, stopped = await _one(
            eng,
            "SELECT outcome, reason_code, finished_at, stopped_at FROM task_run WHERE id = :r",
            {"r": run},
        )
        assert outcome == "interrupted" and reason == "handoff"
        assert finished is not None and stopped is not None
        status_key, retry = await _one(
            eng, "SELECT status_key, retry_count FROM task WHERE id = :t", {"t": tid}
        )
        assert status_key == "qa_ready" and retry == 0
        q_status = (
            await _one(eng, "SELECT status FROM task_question WHERE run_id = :r", {"r": run})
        )[0]
        assert q_status == "open"  # вопрос переживает прогон (решение владельца 22.12)
    finally:
        await eng.dispose()


async def test_ac_4_3_3_2_second_stop_makes_v2_and_overwrites_file(_test_db, tmp_path):
    """AC-4.3.3.2: повторная остановка — запись v2, файл перезаписан."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

        run1 = await _mk_run(eng, tid, agent, stop=True)
        daemon.runner = FakeRunner(script=_stopped_script("версия один"))
        await daemon._run_task(code, agent, "qa_ready", CFG, run1)
        run2 = await _mk_run(eng, tid, agent, stop=True)
        daemon.runner = FakeRunner(script=_stopped_script("версия два"))
        await daemon._run_task(code, agent, "qa_ready", CFG, run2)

        ver, body = await _one(
            eng,
            "SELECT max(version), (SELECT body_md FROM task_artifact WHERE task_id = :t "
            "AND kind='handoff' ORDER BY version DESC LIMIT 1) FROM task_artifact "
            "WHERE task_id = :t AND kind='handoff'",
            {"t": tid},
        )
        assert ver == 2 and body == "версия два"
        doc_path = repo / ".harness" / "handoffs" / f"{code}.md"
        assert doc_path.read_text(encoding="utf-8") == "версия два"
    finally:
        await eng.dispose()


async def test_ac_4_3_3_3_truncated_record_within_db_limit(_test_db, tmp_path):
    """AC-4.3.3.3: 25000 знаков → в записи 20000 с пометкой, файл хранит полный
    текст, ограничение базы ck_task_artifact_handoff_len не нарушено."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        run = await _mk_run(eng, tid, agent, stop=True)
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())
        long_md = "А" * 25000
        daemon.runner = FakeRunner(script=_stopped_script(long_md))
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        body = (
            await _one(
                eng,
                "SELECT body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
                {"t": tid},
            )
        )[0]
        assert len(body) <= 20000
        assert "обрезано" in body
        doc_path = repo / ".harness" / "handoffs" / f"{code}.md"
        assert len(doc_path.read_text(encoding="utf-8")) == 25000
    finally:
        await eng.dispose()


async def test_ac_4_3_3_4_fallback_document_composed_by_daemon(_test_db, tmp_path):
    """AC-4.3.3.4: агент не оставил документ — запасной составлен демоном из
    фактов (пометка «Составлен демоном»), код причины paused, открытые пункты
    и последние действия в тексте."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        # открытый пункт чеклиста — должен попасть в запасной документ
        async with async_sessionmaker(eng)() as s:
            chk = (
                await s.execute(
                    sa.text(
                        "INSERT INTO checklist (id, task_id, kind) "
                        "VALUES (gen_random_uuid(), :t, 'developer') RETURNING id"
                    ),
                    {"t": tid},
                )
            ).scalar_one()
            await s.execute(
                sa.text(
                    "INSERT INTO checklist_item (id, checklist_id, position, kind, "
                    "text, status) VALUES (gen_random_uuid(), :c, 1, 'item', "
                    "'дописать тесты приёма', 'in_progress')"
                ),
                {"c": chk},
            )
            await s.commit()
        run = await _mk_run(eng, tid, agent, stop=True)
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

        def script(req):
            return RunReport(
                status="failed",
                summary_md="",
                outcome_code="no_report",
            )

        daemon.runner = FakeRunner(script=script)
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        body = (
            await _one(
                eng,
                "SELECT body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
                {"t": tid},
            )
        )[0]
        assert "Составлен демоном" in body
        assert "дописать тесты приёма" in body
        assert "Edit report.py" in body  # последние действия из лога прогона
        reason, stopped = await _one(
            eng, "SELECT reason_code, stopped_at FROM task_run WHERE id = :r", {"r": run}
        )
        assert reason == "paused" and stopped is not None
        status_key = (await _one(eng, "SELECT status_key FROM task WHERE id = :t", {"t": tid}))[0]
        assert status_key == "qa_ready"
    finally:
        await eng.dispose()


async def test_ac_4_3_3_5_unavailable_dir_record_without_file(_test_db, tmp_path):
    """AC-4.3.3.5: каталог документа недоступен — записи нет файла, но запись
    артефакта есть, пометка о файле в хронике; закрытие прогона не падает."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        # путь проекта — существующий ФАЙЛ: каталог .harness/handoffs создать нельзя
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        await _set_project_path(eng, str(blocker))
        run = await _mk_run(eng, tid, agent, stop=True)
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())
        daemon.runner = FakeRunner(script=_stopped_script())
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        body = (
            await _one(
                eng,
                "SELECT body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
                {"t": tid},
            )
        )[0]
        assert body == HANDOFF_MD
        chronicle = await _all(eng, "SELECT message FROM chronicle WHERE task_id = :t", {"t": tid})
        assert any("не записан" in row[0] for row in chronicle)
        outcome, reason = await _one(
            eng, "SELECT outcome, reason_code FROM task_run WHERE id = :r", {"r": run}
        )
        assert outcome == "interrupted" and reason == "handoff"
    finally:
        await eng.dispose()


async def test_ac_4_3_3_6_checklist_applied_transition_and_children_not(_test_db, tmp_path):
    """AC-4.3.3.6: чеклист применён, предложенный переход НЕ выполняется, связи
    и подзадачи из отчёта остановленного прогона не применяются."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        async with async_sessionmaker(eng)() as s:
            chk = (
                await s.execute(
                    sa.text(
                        "INSERT INTO checklist (id, task_id, kind) "
                        "VALUES (gen_random_uuid(), :t, 'developer') RETURNING id"
                    ),
                    {"t": tid},
                )
            ).scalar_one()
            await s.execute(
                sa.text(
                    "INSERT INTO checklist_item (id, checklist_id, position, kind, text, status) "
                    "VALUES (gen_random_uuid(), :c, 1, 'item', 'пункт один', 'in_progress')"
                ),
                {"c": chk},
            )
            await s.commit()
        run = await _mk_run(eng, tid, agent, stop=True)
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

        def script(req):
            return RunReport(
                status="success",
                summary_md="готов",
                handoff_md=HANDOFF_MD,
                checklist_updates=[
                    {
                        "checklist_kind": "developer",
                        "item_position": 1,
                        "new_status": "closed",
                        # FNR-22 4.1.1: «неактуален» от агента — только с причиной
                        "reason": "покрыт соседним пунктом",
                    }
                ],
                proposed_transition={"to": "review_ready", "reason": "готово"},
                relations_updates=[
                    {"task_code": "AH-999999", "kind": "do_after", "note": "не должен примениться"}
                ],
                tasks_create=[
                    {
                        "title": "Подзадача, которой быть не должно",
                        "description_md": "не создаётся из остановленного прогона",
                        "priority": "high",
                    }
                ],
            )

        daemon.runner = FakeRunner(script=script)
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        item = await _one(
            eng,
            "SELECT ci.status FROM checklist_item ci JOIN checklist c ON c.id = ci.checklist_id "
            "WHERE c.task_id = :t AND ci.position = 1",
            {"t": tid},
        )
        assert item[0] == "closed"
        status_key, retry = await _one(
            eng, "SELECT status_key, retry_count FROM task WHERE id = :t", {"t": tid}
        )
        assert status_key == "qa_ready" and retry == 0
        relations = await _all(eng, "SELECT id FROM task_relation")
        assert relations == []
        tasks = await _all(eng, "SELECT code FROM task WHERE id <> :t", {"t": tid})
        assert tasks == []
        chronicle = await _all(eng, "SELECT message FROM chronicle WHERE task_id = :t", {"t": tid})
        assert any("Чеклист обновлён" in row[0] for row in chronicle)
    finally:
        await eng.dispose()


async def test_ac_4_3_3_7_report_without_stop_request_ignores_handoff(_test_db, tmp_path):
    """AC-4.3.3.7: отчёт БЕЗ запроса на остановку с полем handoff_md — документ
    не сохраняется, отчёт применяется по обычным правилам."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        run = await _mk_run(eng, tid, agent, stop=False)
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

        def script(req):
            return RunReport(
                status="failed",
                summary_md="смена сессии",
                handoff_md="не должен сохраниться",
                outcome_code="soft_turns",
            )

        daemon.runner = FakeRunner(script=script)
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        artifacts = await _all(eng, "SELECT kind FROM task_artifact WHERE task_id = :t", {"t": tid})
        assert artifacts == []
        outcome, reason = await _one(
            eng, "SELECT outcome, reason_code FROM task_run WHERE id = :r", {"r": run}
        )
        assert outcome == "interrupted" and reason == "soft_turns"
    finally:
        await eng.dispose()


async def test_ac_4_3_3_8_manual_interrupt_no_document(_test_db, tmp_path):
    """AC-4.3.3.8: ручной перехват (ФТ-ah-32) — без документа: stop_requested_at
    не ставится, отмена CancelledError проходит мимо except Exception демона."""
    eng = create_async_engine(URL)
    try:
        from usecase.task.runs import interrupt

        code, agent, tid = await _mk_task(eng)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        run = await _mk_run(eng, tid, agent, stop=False)
        async with async_sessionmaker(eng)() as s:
            from repository.models import Task, User

            task = await s.get(Task, uuid.UUID(tid))
            actor = (
                await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Алексей'"))
            ).scalar_one()
            actor = await s.get(User, actor)
            await interrupt(s, actor, task, "тест перехвата")
        stop_requested, outcome = await _one(
            eng, "SELECT stop_requested_at, outcome FROM task_run WHERE id = :r", {"r": run}
        )
        assert stop_requested is None and outcome == "interrupted"

        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

        class CancelledRunner(FakeRunner):
            async def run(self, req):
                raise asyncio.CancelledError()

        daemon.runner = CancelledRunner()
        with pytest.raises(asyncio.CancelledError):
            await daemon._run_task(code, agent, "qa_ready", CFG, run)
        artifacts = await _all(eng, "SELECT kind FROM task_artifact WHERE task_id = :t", {"t": tid})
        assert artifacts == []
    finally:
        await eng.dispose()
