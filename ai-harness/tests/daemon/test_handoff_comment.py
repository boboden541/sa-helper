"""[handoff]-комментарий демона: сессия кончилась без отчёта агента — след
пишет демон от имени агента (решение владельца 04.11.2026)."""

from __future__ import annotations

import os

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


async def _mk_run(eng):
    """Задача на qa_ready (не-git статус — без worktree) + прогон с логом."""
    async with async_sessionmaker(eng)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_run_log, task_comment, chronicle, "
                "assignment RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        tid, code = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-' || p.next_number, tt.id, "
                    "'Handoff-тест', '', 'qa_ready', fv.id, 'medium', u.id "
                    'FROM project p, task_type tt, flow_version fv, "user" u '
                    "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "AND u.name='Алексей' RETURNING id, code"
                )
            )
        ).one()
        agent = (
            await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Тестировщик'"))
        ).scalar_one()
        run = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no) "
                    "VALUES (gen_random_uuid(), :t, :a, 'qa_ready', 1) RETURNING id"
                ),
                {"t": str(tid), "a": str(agent)},
            )
        ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO task_run_log (id, run_id, seq, kind, text) VALUES "
                "(gen_random_uuid(), :r, 1, 'tool', 'Edit psi.md — правка группы Г8'), "
                "(gen_random_uuid(), :r, 2, 'thinking', 'сверяю редакции эталона')"
            ),
            {"r": str(run)},
        )
        await s.commit()
    return str(code), str(agent), str(run), str(tid)


async def test_handoff_comment(_test_db):
    eng = create_async_engine(URL)
    try:
        code, agent, run, tid = await _mk_run(eng)
        daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

        def script(req):
            return RunReport(status="failed", summary_md="смена сессии", outcome_code="soft_turns")

        daemon.runner = FakeRunner(script=script)
        await daemon._run_task(code, agent, "qa_ready", CFG, run)
        # чтение — строго в контекст-менеджере: сессия без close держит
        # транзакцию и вешает TRUNCATE следующего теста (нашли на прогоне).
        # AH-380: проверяем ТОЧНОЕ число комментариев — any(...) пропускал
        # дубль вставки (run.py и _apply_report_txn писали одни и те же).
        async with async_sessionmaker(eng)() as s:
            res = await s.execute(sa.text("SELECT body FROM task_comment ORDER BY created_at"))
            bodies = res.scalars().all()
        assert len(bodies) == 2, "след сессии + итог отчёта, без дублей"
        handoffs = [b for b in bodies if "[handoff]" in b]
        assert len(handoffs) == 1
        assert "мягким лимитом" in handoffs[0] and "Edit psi.md" in handoffs[0]
        autos = [b for b in bodies if b.startswith("[итог прогона]")]
        assert len(autos) == 1, "страховка демона при пустом comments (failed тоже)"
        assert "смена сессии" in autos[0], "итог — выжимка summary_md отчёта"

        # агент сам отписался — handoff и страховка не пишутся, живёт только
        # его комментарий (ровно один: дубль вставки из run.py убран, AH-380)
        async with async_sessionmaker(eng)() as s:
            run2 = (
                await s.execute(
                    sa.text(
                        "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no) "
                        "VALUES (gen_random_uuid(), :t, :a, 'qa_ready', 2) RETURNING id"
                    ),
                    {"t": tid, "a": agent},
                )
            ).scalar_one()
            await s.commit()

        def script2(req):
            return RunReport(
                status="success",
                summary_md="готово",
                comments=["Сам отписался в карточке"],
            )

        daemon.runner = FakeRunner(script=script2)
        await daemon._run_task(code, agent, "qa_ready", CFG, str(run2))
        async with async_sessionmaker(eng)() as s:
            res = await s.execute(sa.text("SELECT body FROM task_comment ORDER BY created_at"))
            rows = res.scalars().all()
        assert len(rows) == 3, "два комментария первого прогона + один живой агентский"
        assert len([b for b in rows if "[handoff]" in b]) == 1
        assert len([b for b in rows if b.startswith("[итог прогона]")]) == 1, (
            "страховка не дублирует живые комментарии агента"
        )
        assert len([b for b in rows if "Сам отписался" in b]) == 1, (
            "комментарий агента вставлен ровно один раз"
        )

        # success без comments: страховка публикует итог из summary — на
        # карточке ровно ОДИН новый комментарий, handoff не пишется
        async with async_sessionmaker(eng)() as s:
            run3 = (
                await s.execute(
                    sa.text(
                        "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no) "
                        "VALUES (gen_random_uuid(), :t, :a, 'qa_ready', 3) RETURNING id"
                    ),
                    {"t": tid, "a": agent},
                )
            ).scalar_one()
            await s.commit()

        def script3(req):
            return RunReport(
                status="success",
                summary_md="Этап закрыт: страховка сработала один раз",
            )

        daemon.runner = FakeRunner(script=script3)
        await daemon._run_task(code, agent, "qa_ready", CFG, str(run3))
        async with async_sessionmaker(eng)() as s:
            res = await s.execute(sa.text("SELECT body FROM task_comment ORDER BY created_at"))
            rows3 = res.scalars().all()
        assert len(rows3) == 4, "три прошлых комментария + один авто-итог"
        assert len([b for b in rows3 if b.startswith("[итог прогона]")]) == 2
        assert len([b for b in rows3 if "страховка сработала" in b]) == 1, (
            "авто-итог вставлен ровно один раз"
        )
        assert len([b for b in rows3 if "[handoff]" in b]) == 1, (
            "живой отчёт handoff-след не порождает"
        )
    finally:
        await eng.dispose()
