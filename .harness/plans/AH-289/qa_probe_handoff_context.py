"""QA-проба AH-289 (СТ FNR_17 §4.3.4) — ручные сценарии handoff-документа в контексте.

НЕ КОММИТИТЬ И НЕ ОСТАВЛЯТЬ В РЕПО. Скопировать в ai-harness/tests/daemon/ под
именем test_zz_qa_probe_handoff_context.py, затем из каталога ai-harness:

  TEST_DATABASE_URL="postgresql+asyncpg://harness:harness@postgres:5432/ai_harness_ah289_qa" \\
    python -m pytest tests/daemon/test_zz_qa_probe_handoff_context.py -v

После проверки файл УДАЛИТЬ. Пробы идут на ДРУГИХ данных, чем автотесты
test_handoff_context.py, и закрывают то, чего в автотестах нет:

  P1 (чеклист п.11, advisory A2 ревью): код handoff, записи документа НЕТ
     → прежний блок последних действий, секции документа нет
  P2 (чеклист п.11, advisory A2 ревью): код paused, записи документа НЕТ
     → прежний блок последних действий
  P3 (чеклист п.4, наблюдаемая поверхность): секция видна в ЛОГЕ прогона
     (task_run_log, kind='prompt') — то, что человек видит через
     GET /runs/{run_id}/log и панель «вкладка Агент»
  P4 (чеклист п.12, advisory A4 ревью, фолбэк): свой агент не имел обрывов,
     обрыв handoff с документом оставил ДРУГОЙ агент → секция документа есть
  P5 (чеклист п.12, advisory A4 ревью, предпочтение): свой более старый
     failed на том же статусе — документ чужого свежего handoff НЕ входит
  P6 (чеклист п.10): база, не файл — на диске файл 25000 знаков, в записи
     первые 20000 с пометкой обрезки §4.3.3; в контексте запись с пометкой
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from daemon.runner.agent_runner import FakeRunner, RunReport
from daemon.scheduler.scheduler import Daemon

URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)
CFG = {"daemon.timeout_start_seconds": "5", "daemon.timeout_work_seconds": "10"}

DOC_TITLE = "## Handoff — документ предыдущего агента"
ACT_TITLE = "## Handoff — последние действия предыдущего агента"
# пометка обрезки записи §4.3.3 (handoff.py TRUNCATE_MARK) — своя формулировка
MARK = "\n\n> …обрезано до 20000 знаков при сохранении записи; полный текст — в файле документа"


async def _mk_task(eng, status_key: str = "qa_ready"):
    """Задача на не-git статусе + агент «Тестировщик» (конвенция тестов демона)."""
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
                    "SELECT gen_random_uuid(), p.id, :c, tt.id, 'QA-проба 4.3.4', '', :sk, "
                    "fv.id, 'medium', u.id "
                    'FROM project p, task_type tt, flow_version fv, "user" u '
                    "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "AND u.name='Алексей' RETURNING id, "
                    "(SELECT id FROM \"user\" WHERE name='Тестировщик')"
                ),
                {"c": code, "sk": status_key},
            )
        ).one()
        other = (
            await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Планировщик'"))
        ).scalar_one()
        await s.commit()
    return code, str(agent), str(tid), str(other)


async def _mk_run(eng, tid, agent, status_key="qa_ready", stop=False, mark=""):
    async with async_sessionmaker(eng)() as s:
        run = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no) "
                    "VALUES (gen_random_uuid(), :t, :a, :sk, 1) RETURNING id"
                ),
                {"t": tid, "a": agent, "sk": status_key},
            )
        ).scalar_one()
        if stop:  # CHECK ck_task_run_stop_state: stopped_at требует stop_requested_at
            await s.execute(
                sa.text("UPDATE task_run SET stop_requested_at = now() WHERE id = :r"),
                {"r": run},
            )
        await s.execute(
            sa.text(
                "INSERT INTO task_run_log (id, run_id, seq, kind, text) VALUES "
                "(gen_random_uuid(), :r, 1, 'tool', :m1), "
                "(gen_random_uuid(), :r, 2, 'thinking', 'сверяю контракт')"
            ),
            {"r": run, "m1": f"Bash pytest -q — хвост {mark}"},
        )
        await s.commit()
    return str(run)


async def _close_run(eng, run_id, outcome, reason, stopped=False, age_minutes=None):
    sets = ["outcome = :o", "reason_code = :rc", "finished_at = now()"]
    if stopped:
        sets.append("stopped_at = now()")
    if age_minutes is not None:
        sets.append(f"started_at = now() - interval '{int(age_minutes)} minutes'")
    async with async_sessionmaker(eng)() as s:
        await s.execute(
            sa.text(f"UPDATE task_run SET {', '.join(sets)} WHERE id = :r"),
            {"r": run_id, "o": outcome, "rc": reason},
        )
        await s.commit()


async def _add_artifact(eng, tid, agent, body, version=1):
    async with async_sessionmaker(eng)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO task_artifact (id, task_id, kind, version, body_md, created_by) "
                "VALUES (gen_random_uuid(), :t, 'handoff', :v, :b, :a)"
            ),
            {"t": tid, "v": version, "b": body, "a": agent},
        )
        await s.commit()


async def _context(eng, tid, code, agent, status_key="qa_ready", log=False):
    """Контекст нового прогона; log=True — дополнительно текст строки kind='prompt'."""
    fresh = await _mk_run(eng, tid, agent, status_key)
    daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())
    await daemon._run_task(code, agent, status_key, CFG, fresh)
    ctx = daemon.runner.requests[0].context_md
    if not log:
        return ctx
    async with async_sessionmaker(eng)() as s:
        prompt = (
            await s.execute(
                sa.text(
                    "SELECT text FROM task_run_log WHERE run_id = :r AND kind = 'prompt' "
                    "ORDER BY seq LIMIT 1"
                ),
                {"r": fresh},
            )
        ).scalar_one_or_none()
    return ctx, (prompt or "")


# ---------- P1: advisory A2 — код handoff, записи документа нет ----------


async def test_p1_handoff_code_without_record_falls_back_to_actions(_test_db):
    eng = create_async_engine(URL)
    try:
        code, agent, tid, _other = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True, mark="без документа")
        await _close_run(eng, run1, "interrupted", "handoff", stopped=True)

        ctx = await _context(eng, tid, code, agent)
        assert ACT_TITLE in ctx, "ожидали запасной блок последних действий"
        assert "хвост без документа" in ctx
        assert DOC_TITLE not in ctx
    finally:
        await eng.dispose()


# ---------- P2: advisory A2 — код paused, записи документа нет ----------


async def test_p2_paused_code_without_record_falls_back_to_actions(_test_db):
    eng = create_async_engine(URL)
    try:
        code, agent, tid, _other = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True, mark="пауза без записи")
        await _close_run(eng, run1, "interrupted", "paused", stopped=True)

        ctx = await _context(eng, tid, code, agent)
        assert ACT_TITLE in ctx
        assert "хвост пауза без записи" in ctx
        assert DOC_TITLE not in ctx
    finally:
        await eng.dispose()


# ---------- P3: секция наблюдаема в логе прогона (kind='prompt') ----------


async def test_p3_section_visible_in_run_log_prompt(_test_db):
    eng = create_async_engine(URL)
    try:
        code, agent, tid, _other = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True, mark="для лога")
        await _close_run(eng, run1, "interrupted", "handoff", stopped=True)
        await _add_artifact(eng, tid, agent, "# Документ для лога\n\n## Осталось\n- досмотреть\n")

        ctx, prompt = await _context(eng, tid, code, agent, log=True)
        assert DOC_TITLE in prompt, "секции нет в kind='prompt' лога прогона"
        assert "Документ для лога" in prompt
        assert ACT_TITLE not in prompt
        # и в самом контексте то же самое (согласованность поверхностей)
        assert f"{DOC_TITLE}\n\n# Документ для лога" in ctx
    finally:
        await eng.dispose()


# ---------- P4: advisory A4 — фолбэк «любой обрыв»: чужой handoff с документом ----------


async def test_p4_other_agent_handoff_used_when_own_has_nothing(_test_db):
    eng = create_async_engine(URL)
    try:
        code, agent, tid, other = await _mk_task(eng)
        run_other = await _mk_run(eng, tid, other, stop=True, mark="чужой")
        await _close_run(eng, run_other, "interrupted", "handoff", stopped=True, age_minutes=30)
        await _add_artifact(eng, tid, other, "# Чужой документ\n\n- продолжать отсюда\n")

        ctx = await _context(eng, tid, code, agent)
        assert f"{DOC_TITLE}\n\n# Чужой документ" in ctx
        assert ACT_TITLE not in ctx
    finally:
        await eng.dispose()


# ---------- P5: advisory A4 — предпочтение: свой старее, чужой свежее ----------


async def test_p5_own_older_failed_beats_fresher_other_agent_handoff(_test_db):
    eng = create_async_engine(URL)
    try:
        code, agent, tid, other = await _mk_task(eng)
        run_own = await _mk_run(eng, tid, agent, mark="свой")
        await _close_run(eng, run_own, "failed", "turns_limit", age_minutes=120)
        run_other = await _mk_run(eng, tid, other, stop=True, mark="чужой свежий")
        await _close_run(eng, run_other, "interrupted", "handoff", stopped=True, age_minutes=10)
        await _add_artifact(eng, tid, other, "# Чужой свежий документ\n")

        ctx = await _context(eng, tid, code, agent)
        assert DOC_TITLE not in ctx, "чужой свежий handoff не должен вытеснить свой обрыв"
        assert "Чужой свежий документ" not in ctx
        assert ACT_TITLE in ctx
        assert "хвост свой" in ctx
    finally:
        await eng.dispose()


# ---------- P6: база, не файл — усечённая запись с пометкой §4.3.3 ----------


async def test_p6_truncated_record_shown_as_in_db_not_file(_test_db, tmp_path):
    eng = create_async_engine(URL)
    try:
        code, agent, tid, _other = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True, mark="усечённый")
        await _close_run(eng, run1, "interrupted", "handoff", stopped=True)
        full = "Б" * 25000
        record = full[: 20000 - len(MARK)] + MARK  # как пишет приём §4.3.3
        await _add_artifact(eng, tid, agent, record)

        ctx = await _context(eng, tid, code, agent)
        assert f"{DOC_TITLE}\n\n{record}" in ctx, "в контексте запись БД с пометкой"
        assert MARK in ctx
        assert "Б" * 20100 not in ctx, "полного файла в контексте быть не должно"
    finally:
        await eng.dispose()
