"""Стековые операции (СТ FNR_18 4.2.5): приём из отчёта QA при включённом ключе
и in_testing-прогоне, отказ при непустой очереди задачи; окно рестарта —
исполнение при пустом конвейере, отложение при непустом, TTL → expired,
реконсиляция executing → done."""

from __future__ import annotations

import datetime as dt
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.runner.report_contract import parse_report
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


def _maker2(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def _reset(_test_db):
    async with _maker2(_test_db)() as s:
        await s.execute(
            sa.text("DELETE FROM app_setting WHERE key LIKE 'daemon.stack_op%'")
        )
        await s.commit()


def _daemon(_test_db):
    return Daemon(_maker2(_test_db), runner=None)


async def _mk_qa_run(_test_db):
    agent_id, code = await _ready_task(_test_db, status="in_testing")
    async with _maker2(_test_db)() as s:
        task = (
            await s.execute(sa.text("SELECT id FROM task WHERE code=:c"), {"c": code})
        ).scalar_one()
        run_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key) "
                    "VALUES (gen_random_uuid(), :t, :a, 'in_testing') RETURNING id"
                ),
                {"t": str(task), "a": agent_id},
            )
        ).scalar_one()
        await s.commit()
    return str(task), str(run_id), code, agent_id


def test_report_parses_stack_op():
    text = (
        '{"status": "success", "summary_md": "проба", '
        '"stack_op": {"op": "restart_daemon", "note": "проверка рестарта"}}'
    )
    report = parse_report(text)
    assert report.stack_op == {"op": "restart_daemon", "note": "проверка рестарта"}
    unknown = parse_report(
        '{"status": "success", "stack_op": {"op": "nuke_everything"}}'
    )
    assert unknown.stack_op is None, "неизвестная операция не проходит разбор"


async def test_apply_accepts_qa_run_and_dedupes(_test_db):
    await _reset(_test_db)
    tid, run_id, code, agent_id = await _mk_qa_run(_test_db)
    d = _daemon(_test_db)
    async with _maker2(_test_db)() as s:
        from repository.models import Task as TaskModel

        task_orm = await s.get(TaskModel, uuid.UUID(tid))
    report = parse_report(
        '{"status": "success", "stack_op": {"op": "restart_daemon", "note": "n"}}'
    )
    await d._apply_stack_op(task_orm, run_id, report)
    async with _maker2(_test_db)() as s:
        n = (await s.execute(sa.text("SELECT count(*) FROM qa_stack_op"))).scalar_one()
    assert n == 1
    # вторая незавершённая той же задачи — отказ (хроника), дубля нет
    await d._apply_stack_op(task_orm, run_id, report)
    async with _maker2(_test_db)() as s:
        n = (await s.execute(sa.text("SELECT count(*) FROM qa_stack_op"))).scalar_one()
        chron = (
            await s.execute(
                sa.text("SELECT message FROM chronicle WHERE message LIKE '%уже есть незавершённая%'")
            )
        ).scalar_one_or_none()
    assert n == 1 and chron is not None


async def test_apply_rejects_non_qa_run(_test_db):
    await _reset(_test_db)
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    async with _maker2(_test_db)() as s:
        task = (
            await s.execute(sa.text("SELECT id FROM task WHERE code=:c"), {"c": code})
        ).scalar_one()
        run_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key) "
                    "VALUES (gen_random_uuid(), :t, :a, 'in_progress') RETURNING id"
                ),
                {"t": str(task), "a": agent_id},
            )
        ).scalar_one()
        await s.commit()
    async with _maker2(_test_db)() as s:
        from repository.models import Task as TaskModel

        task_orm = await s.get(TaskModel, task)
    d = _daemon(_test_db)
    report = parse_report('{"status": "success", "stack_op": {"op": "restart_daemon"}}')
    await d._apply_stack_op(task_orm, str(run_id), report)
    async with _maker2(_test_db)() as s:
        n = (await s.execute(sa.text("SELECT count(*) FROM qa_stack_op"))).scalar_one()
        chron = (
            await s.execute(sa.text("SELECT message FROM chronicle WHERE message LIKE '%не QA-прогона%'"))
        ).scalar_one_or_none()
    assert n == 0 and chron is not None


async def test_window_execute_and_reconcile(_test_db, monkeypatch):
    await _reset(_test_db)
    tid, run_id, code, agent_id = await _mk_qa_run(_test_db)
    d = _daemon(_test_db)
    async with _maker2(_test_db)() as s:
        from repository.models import Task as TaskModel

        task_orm = await s.get(TaskModel, uuid.UUID(tid))
    report = parse_report('{"status": "success", "stack_op": {"op": "restart_daemon"}}')
    await d._apply_stack_op(task_orm, run_id, report)
    # прогон ещё жив → конвейер непуст → отложение, исполнения нет
    async with _maker2(_test_db)() as s:
        spawned = await d._tick_stack_ops(s, {})
        status = (
            await s.execute(sa.text("SELECT status FROM qa_stack_op LIMIT 1"))
        ).scalar_one()
    assert spawned == 0 and status == "deferred"
    # прогон закрыт → окно пусто → executing (рестарт в юните не зовём:
    # create_subprocess_exec подменён)
    async with _maker2(_test_db)() as s:
        await s.execute(sa.text("UPDATE task_run SET finished_at=now() WHERE id=:r"), {"r": run_id})
        await s.commit()

    class _FakeProc:
        async def communicate(self):
            return b"", b""

        def kill(self):
            pass

    async def fake_exec(*a, **k):
        k.get("start_new_session")
        return _FakeProc()

    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)
    async with _maker2(_test_db)() as s:
        spawned = await d._tick_stack_ops(s, {})
        status = (
            await s.execute(sa.text("SELECT status FROM qa_stack_op LIMIT 1"))
        ).scalar_one()
    assert spawned == 1 and status == "executing"
    # реконсиляция: executing старше 3 минут + демон жив → done
    async with _maker2(_test_db)() as s:
        await s.execute(
            sa.text(
                "UPDATE qa_stack_op SET updated_at = now() - interval '4 minutes' "
                "WHERE status='executing'"
            )
        )
        await s.commit()
        await d._tick_stack_ops(s, {})
        row = (
            await s.execute(sa.text("SELECT status, (executed_at IS NOT NULL) AS ex FROM qa_stack_op LIMIT 1"))
        ).first()
    assert row.status == "done" and row.ex


async def test_ttl_expires_deferred(_test_db):
    await _reset(_test_db)
    tid, run_id, code, agent_id = await _mk_qa_run(_test_db)
    d = _daemon(_test_db)
    async with _maker2(_test_db)() as s:
        from repository.models import Task as TaskModel

        task_orm = await s.get(TaskModel, uuid.UUID(tid))
    report = parse_report('{"status": "success", "stack_op": {"op": "restart_daemon"}}')
    await d._apply_stack_op(task_orm, run_id, report)
    # конвейер непуст (прогон жив) и операция старше TTL → expired
    async with _maker2(_test_db)() as s:
        await s.execute(
            sa.text(
                "UPDATE qa_stack_op SET created_at = now() - interval '45 minutes' "
                "WHERE status='requested'"
            )
        )
        await s.commit()
        await d._tick_stack_ops(s, {"daemon.stack_op_ttl_minutes": "30"})
        status = (
            await s.execute(sa.text("SELECT status FROM qa_stack_op LIMIT 1"))
        ).scalar_one()
    assert status == "expired"


async def test_disabled_key_rejects_apply(_test_db):
    await _reset(_test_db)
    tid, run_id, code, agent_id = await _mk_qa_run(_test_db)
    async with _maker2(_test_db)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES ('daemon.stack_op_enabled','false') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
        await s.commit()
    async with _maker2(_test_db)() as s:
        from repository.models import Task as TaskModel

        task_orm = await s.get(TaskModel, uuid.UUID(tid))
    d = _daemon(_test_db)
    report = parse_report('{"status": "success", "stack_op": {"op": "restart_daemon"}}')
    await d._apply_stack_op(task_orm, run_id, report)
    async with _maker2(_test_db)() as s:
        n = (await s.execute(sa.text("SELECT count(*) FROM qa_stack_op"))).scalar_one()
    assert n == 0
