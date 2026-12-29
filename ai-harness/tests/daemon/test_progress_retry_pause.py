"""Пауза после промежуточного отчёта без перехода (29.12.2026).

Раньше любой «успех без перехода» ждал максимальную ступень лестницы — 15 минут:
защита от вечного цикла 29.10, когда других предохранителей не было. За неделю
это 42 паузы и 13 часов простоя, в основном у разработчиков, честно сдающих
промежуточные отчёты. Теперь прогон, продвинувший работу (критерий дозора
застоя), ждёт первую ступень; ничего не изменивший — по-прежнему максимум."""

from __future__ import annotations

import asyncio
import datetime as dt

import sqlalchemy as sa
from repository.models import Task

from daemon.scheduler.helpers import _retry_at_from_run
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

CFG = {"daemon.retry_pauses_minutes": "1,5,15"}
NOW = dt.datetime(2026, 12, 29, 18, 0, tzinfo=dt.timezone.utc)


def _minutes(at: dt.datetime | None) -> float:
    assert at is not None
    return (at - NOW).total_seconds() / 60


def test_progressed_success_waits_first_step():
    row = (NOW, 1, "success", "in_progress", None)
    assert _minutes(_retry_at_from_run(row, "in_progress", CFG, progressed=True)) == 1


def test_idle_success_still_waits_longest_step():
    row = (NOW, 1, "success", "in_progress", None)
    assert _minutes(_retry_at_from_run(row, "in_progress", CFG, progressed=False)) == 15
    assert _minutes(_retry_at_from_run(row, "in_progress", CFG)) == 15, "по умолчанию — как было"


def test_progress_does_not_shorten_human_interrupt_or_failures():
    interrupted = (NOW, 1, "interrupted", "in_progress", None)
    assert _minutes(_retry_at_from_run(interrupted, "in_progress", CFG, progressed=True)) == 15
    failed = (NOW, 3, "failed", "in_progress", "no_report")
    assert _minutes(_retry_at_from_run(failed, "in_progress", CFG, progressed=True)) == 15


def test_success_on_other_status_unchanged():
    """Успех на прошлом статусе (переход состоялся) — лестница по попытке, как раньше."""
    row = (NOW, 1, "success", "todo", None)
    assert _minutes(_retry_at_from_run(row, "in_progress", CFG, progressed=True)) == 1


_LAUNCH_CFG = {
    "daemon.max_runs_per_task": "40",
    "daemon.max_attempts": "3",
    "daemon.max_parallel": "4",
    "daemon.timeout_start_seconds": "300",
    "daemon.timeout_work_seconds": "1800",
    "daemon.retry_pauses_minutes": "1,5,15",
}


async def _launch_after_interim_report(_test_db, stall_count: int) -> int:
    from daemon.scheduler.scheduler import Daemon

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        task.stall_count = stall_count
        await s.execute(
            sa.text(
                "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no, "
                "started_at, finished_at, outcome) VALUES (gen_random_uuid(), :t, :a, "
                "'in_progress', 1, now() - interval '20 minutes', "
                "now() - interval '3 minutes', 'success')"
            ),
            {"t": str(task.id), "a": str(agent_id)},
        )
        await s.commit()
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        launched = await daemon._launch_ready(s, dict(_LAUNCH_CFG))
    for job in daemon._active.values():
        job.cancel()
    await asyncio.gather(*daemon._active.values(), return_exceptions=True)
    return launched


async def test_launch_restarts_progressing_task_after_short_pause(_test_db):
    assert await _launch_after_interim_report(_test_db, stall_count=0) == 1


async def test_launch_holds_idle_task_for_long_pause(_test_db):
    assert await _launch_after_interim_report(_test_db, stall_count=1) == 0
