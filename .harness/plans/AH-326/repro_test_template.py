"""ВРЕМЕННОЕ репро AH-326 (планировщик, удалить после прогона).

Принудительная остановка прогона со стоп-запросом (раннер без доставки,
СТ FNR_17 §4.3.1) должна составлять запасной документ передачи (§4.3.3.2 п.8):
файл .harness/handoffs/<код>.md + запись task_artifact kind=handoff.
"""

from __future__ import annotations

import asyncio
import os

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from daemon.runner.agent_runner import FakeRunner
from daemon.config import load_daemon_settings
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)


async def test_ah326_repro_force_stop_makes_handoff(_test_db):
    eng = create_async_engine(URL)
    maker = _maker(eng)
    daemon = None
    try:
        _, code = await _ready_task(_test_db)
        async with maker() as s:
            agent_id = str(
                (
                    await s.execute(
                        sa.text('SELECT id FROM "user" WHERE name = :n'), {"n": "Разработчик"}
                    )
                ).scalar_one()
            )
            task_id = str(
                (
                    await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
                ).scalar_one()
            )
        daemon = Daemon(maker, FakeRunner())  # can_deliver_stop = False → force сразу

        # прогон с логом действий, резерв задачи (образец _make_run тестов)
        import uuid as _uuid

        from repository.models import Task, TaskRun, TaskRunLog

        rid = _uuid.uuid4()
        async with maker() as s:
            task = (
                await s.execute(sa.select(Task).where(Task.id == _uuid.UUID(task_id)))
            ).scalar_one()
            task.reserved_by = _uuid.UUID(agent_id)
            task.status_key = "in_progress"
            s.add(
                TaskRun(
                    id=rid,
                    task_id=task.id,
                    agent_id=_uuid.UUID(agent_id),
                    status_key="in_progress",
                    attempt_no=1,
                )
            )
            s.add(TaskRunLog(run_id=rid, seq=1, kind="tool", text="Read handoff.py"))
            await s.commit()
        run_id = str(rid)

        # живая сопрограмма прогона прямо в daemon._active (раннер не участвует)
        async def _body():
            await asyncio.sleep(300)

        t = asyncio.get_running_loop().create_task(_body())
        daemon._active[run_id] = t
        daemon._runs[run_id] = {
            "task_code": code,
            "status_key": "in_progress",
            "agent_id": agent_id,
        }

        # зона остановки: глобальная пауза
        async with maker() as s:
            await s.execute(
                sa.text(
                    "INSERT INTO app_setting (key, value) VALUES ('daemon.paused','true') "
                    "ON CONFLICT (key) DO UPDATE SET value = 'true'"
                )
            )
            await s.commit()

        async with maker() as s:
            cfg = await load_daemon_settings(s)
            requested, stopped = await daemon._tick_stops(s, cfg)
        print(f"\ntick_stops: requested={requested} stopped={stopped}")

        async with maker() as s:
            art = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT version, body_md FROM task_artifact "
                            "WHERE task_id = :t AND kind = 'handoff'"
                        ),
                        {"t": task_id},
                    )
                )
                .mappings()
                .all()
            )
            row = (
                await s.execute(
                    sa.text("SELECT outcome, reason_code, stopped_at FROM task_run WHERE id = :r"),
                    {"r": run_id},
                )
            ).one()
        from infrastructure.paths import host_to_container

        async with maker() as s:
            proj = str(
                (
                    await s.execute(
                        sa.text("SELECT path FROM project WHERE mnemonic='AH'")
                    )
                ).scalar_one()
            )
        doc_path = os.path.join(
            host_to_container(proj), ".harness", "handoffs", f"{code}.md"
        )
        has_file = os.path.isfile(doc_path)
        print(f"run outcome={row.outcome} reason_code={row.reason_code} stopped={row.stopped_at}")
        print(f"handoff records={len(art)} file={has_file} ({doc_path})")

        assert row.outcome == "interrupted" and row.reason_code == "paused"
        # СТ §4.3.3.2 п.8: документ составляется демоном в ОБОИХ местах
        assert len(art) == 1, f"записи handoff нет: {len(art)} (баг AH-326)"
        assert "Составлен демоном" in art[0]["body_md"]
        assert has_file, f"файла документа нет: {doc_path} (баг AH-326)"
        assert "Read handoff.py" in art[0]["body_md"]
    finally:
        if daemon is not None and daemon._active:
            for tt in list(daemon._active.values()):
                tt.cancel()
            await asyncio.gather(*daemon._active.values(), return_exceptions=True)
        async with maker() as s:
            await s.execute(
                sa.text("UPDATE app_setting SET value='false' WHERE key='daemon.paused'")
            )
            await s.commit()
        await eng.dispose()
