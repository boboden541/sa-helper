"""QA-проба AH-288 (СТ FNR_17 §4.3.3) — ручные сценарии приёма остановленного прогона.

НЕ КОММИТИТЬ И НЕ ОСТАВЛЯТЬ В РЕПО. Скопировать в ai-harness/tests/daemon/ под
именем test_zz_qa_probe_handoff.py, затем из каталога ai-harness:

  TEST_DATABASE_URL="postgresql+asyncpg://harness:harness@postgres:5432/ai_harness_ah288_qa" \\
    python -m pytest tests/daemon/test_zz_qa_probe_handoff.py -v

После проверки файл УДАЛИТЬ. Пробы идут на ДРУГИХ данных, чем автотесты
test_handoff_document.py: собственный markdown-документ, ветвь «у проекта нет
path» (advisory-1 ревью — отдельного автотеста нет), инвариант CHECK лимита.

  P1 (чеклист п.7): байт-в-байт — файл == запись handoff == текст отчёта
  P2 (чеклист п.10): project.path = NULL → запись есть, файла нет, хроника
      «у проекта нет пути», прогон закрыт «прерван»/handoff
  P3 (чеклист п.6): INSERT handoff 20001 знак отклонён CHECK, 20000 — принят
"""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from daemon.runner.agent_runner import FakeRunner, RunReport
from daemon.scheduler.scheduler import Daemon

URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)
CFG = {"daemon.timeout_start_seconds": "5", "daemon.timeout_work_seconds": "10"}

# свой текст с разделами markdown — НЕ тот, что в автотестах
P1_MD = (
    "# Передача: приём остановленного прогона\n\n"
    "## Сделано\n- реализован приём отчёта и файл документа\n\n"
    "## Осталось\n- ручной прогон по чеклисту AH-288 (15 пунктов)\n"
)
P2_MD = "документ при остановке на проекте без пути\n"


async def _mk_task(eng, status_key: str = "qa_ready"):
    """Задача на не-git статусе + агент (seed проекта AH, конвенция тестов демона)."""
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
                    "SELECT gen_random_uuid(), p.id, :c, tt.id, 'QA-проба handoff', '', :sk, "
                    "fv.id, 'medium', u.id FROM project p, task_type tt, flow_version fv, "
                    '"user" u WHERE p.mnemonic=\'AH\' AND tt.key=\'common_task\' '
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "AND u.name='Алексей' RETURNING id, "
                    '(SELECT id FROM "user" WHERE name=\'Тестировщик\')'
                ),
                {"c": code, "t": "QA-проба handoff", "sk": status_key},
            )
        ).one()
        await s.commit()
    return code, str(agent), str(tid)


async def _set_project_path(eng, path: str | None) -> None:
    async with async_sessionmaker(eng)() as s:
        await s.execute(sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"), {"p": path})
        await s.commit()


async def _mk_run(eng, tid, agent, status_key: str = "qa_ready"):
    """Прогон со стоп-запросом (ставит §4.3.1 — здесь прямой записью, AH-286 ещё
    не сделана) и строкой лога действий."""
    async with async_sessionmaker(eng)() as s:
        run = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no, "
                    "stop_requested_at) VALUES (gen_random_uuid(), :t, :a, :sk, 1, now()) "
                    "RETURNING id"
                ),
                {"t": tid, "a": agent, "sk": status_key},
            )
        ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO task_run_log (id, run_id, seq, kind, text) VALUES "
                "(gen_random_uuid(), :r, 1, 'tool', 'Edit handoff.py — правка документа'), "
                "(gen_random_uuid(), :r, 2, 'thinking', 'сверяю план QA')"
            ),
            {"r": run},
        )
        await s.commit()
    return str(run)


async def _one(eng, sql: str, params: dict | None = None):
    async with async_sessionmaker(eng)() as s:
        return (await s.execute(sa.text(sql), params or {})).one()


async def _stopped_daemon(eng, text: str):
    daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

    def script(req):
        return RunReport(
            status="success",
            summary_md="остановлен по запросу — проба QA",
            handoff_md=text,
            proposed_transition={"to": "review_ready", "reason": "не должен примениться"},
        )

    daemon.runner = FakeRunner(script=script)
    return daemon


async def test_p1_file_and_record_byte_exact(_test_db, tmp_path):
    """P1: свой markdown-документ — файл .harness/handoffs/<код>.md, запись handoff
    v1 и поле handoff_md совпадают байт-в-байт; прогон закрыт, статус/попытки прежние."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        repo = tmp_path / "целевой-репо"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        run = await _mk_run(eng, tid, agent)
        daemon = await _stopped_daemon(eng, P1_MD)
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        doc_path = repo / ".harness" / "handoffs" / f"{code}.md"
        assert doc_path.is_file(), f"нет файла {doc_path}"
        assert doc_path.read_text(encoding="utf-8") == P1_MD
        ver, body = await _one(
            eng,
            "SELECT version, body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
            {"t": tid},
        )
        assert ver == 1 and body == P1_MD
        outcome, reason = await _one(
            eng,
            "SELECT outcome, reason_code FROM task_run WHERE id = :r",
            {"r": run},
        )
        assert outcome == "interrupted" and reason == "handoff"
        status_key, retry = await _one(
            eng, "SELECT status_key, retry_count FROM task WHERE id = :t", {"t": tid}
        )
        assert status_key == "qa_ready" and retry == 0
        chronicle = await _all_messages(eng, tid)
        assert any("принят от агента" in m for m in chronicle), chronicle
        assert any("handoff v1" in m for m in chronicle), chronicle
        # предложенный переход из отчёта остановленного прогона не выполняется
        assert status_key == "qa_ready"
    finally:
        await eng.dispose()


async def test_p2_project_without_path_record_without_file(_test_db):
    """P2 (advisory-1 ревью): у проекта нет пути — запись handoff есть, файла нет,
    в хронике пометка «у проекта нет пути», закрытие прогона не падает.
    Уточнение тестировщика (11.12.2026, прогон AH-288): project.path NOT NULL
    (core.py:27; UPDATE path=NULL даёт NotNullViolationError) — совет ревью
    «project.path = NULL» неисполним; ветвь handoff.py:228 (`not project.path`)
    достигается пустой строкой — она и используется."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        await _set_project_path(eng, "")
        run = await _mk_run(eng, tid, agent)
        daemon = await _stopped_daemon(eng, P2_MD)
        await daemon._run_task(code, agent, "qa_ready", CFG, run)

        body = (
            await _one(
                eng,
                "SELECT body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
                {"t": tid},
            )
        )[0]
        assert body == P2_MD
        outcome, reason, stopped = await _one(
            eng,
            "SELECT outcome, reason_code, stopped_at FROM task_run WHERE id = :r",
            {"r": run},
        )
        assert outcome == "interrupted" and reason == "handoff" and stopped is not None
        chronicle = await _all_messages(eng, tid)
        assert any("у проекта нет пути" in m for m in chronicle), chronicle
    finally:
        await eng.dispose()


async def test_p3_db_limit_invariant(_test_db):
    """P3: инвариант базы, на котором стоит обрезка записи: handoff 20001 знак
    отклоняется CHECK, 20000 — принимается; другой вид лимитом не связан."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        async with async_sessionmaker(eng)() as s:
            cases = [
                (20001, "handoff", 901, False),
                (20000, "handoff", 902, True),
                (20001, "dev_report", 903, True),
            ]
            for size, kind, ver, should_pass in cases:
                try:
                    async with s.begin_nested():
                        await s.execute(
                            sa.text(
                                "INSERT INTO task_artifact (id, task_id, kind, version, "
                                "body_md, created_by) VALUES (gen_random_uuid(), :t, :k, :v, "
                                ":b, :a)"
                            ),
                            {"t": tid, "k": kind, "v": ver, "b": "х" * size, "a": agent},
                        )
                    accepted = True
                except IntegrityError:
                    accepted = False
                assert accepted == should_pass, (
                    f"{kind} {size} знаков: принят={accepted}, ожидалось={should_pass}"
                )
    finally:
        await eng.dispose()


async def _all_messages(eng, tid) -> list[str]:
    async with async_sessionmaker(eng)() as s:
        rows = (
            await s.execute(
                sa.text("SELECT message FROM chronicle WHERE task_id = :t"), {"t": tid}
            )
        ).all()
    return [r[0] for r in rows]


@pytest.fixture(autouse=True)
def _require_db_env():
    """Защита от запуска мимо тестовой БД: проба требует TEST_DATABASE_URL."""
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.fail("Задай TEST_DATABASE_URL на свою QA-базу (см. шапку файла)")
