"""Цикл MIGRATION_LIMIT ↔ AUTO_UNBLOCK (AH-488, 29.12.2026): лимит миграций
считал прогоны за всю жизнь этапа и не сбрасывался снятием блока, а
AUTO_UNBLOCK снимал блок лимита, раз у задачи есть закрытые связи, — 6362
записи хроники за три часа."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task

from daemon.scheduler.migration_limit import stage_migrations
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

_INSERT_BLOCKER = (
    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
    "status_key, flow_version_id, priority, author_id) "
    "SELECT gen_random_uuid(), p.id, 'AH-998', t.id, 'Блокер', '', 'done', fv.id, 'low', u.id "
    "FROM project p, task_type t, flow_version fv, \"user\" u WHERE p.mnemonic='AH' "
    "AND t.key='common_task' AND fv.task_type_id=t.id AND fv.is_current AND u.name='Алексей' "
    "RETURNING id"
)


async def _block_with_closed_blocker(s, code: str, rule: str) -> None:
    await s.execute(
        sa.text(
            "UPDATE task SET status_key='blocked', blocked_rule=:r, blocked_reason='x' "
            "WHERE code = :c"
        ),
        {"c": code, "r": rule},
    )
    other = (await s.execute(sa.text(_INSERT_BLOCKER))).scalar_one()
    me = (await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})).scalar_one()
    await s.execute(
        sa.text(
            "INSERT INTO task_relation (id, from_task, to_task, kind) "
            "VALUES (gen_random_uuid(), :me, :other, 'blocked_by')"
        ),
        {"me": str(me), "other": str(other)},
    )
    await s.commit()


async def test_unblock_keeps_human_block_rules(_test_db):
    """Блок лимита снимает человек: закрытые связи AUTO_UNBLOCK его не снимают."""
    _agent, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        await _block_with_closed_blocker(s, code, "MIGRATION_LIMIT")
        await daemon._tick_unblock(s)
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "blocked" and task.blocked_rule == "MIGRATION_LIMIT"


async def test_stage_migrations_count_restarts_after_unblock(_test_db):
    """Человек снял блок (runs_reset_at) — миграции этапа считаются с нуля."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)

    async def add_migration(s, task_id) -> None:
        await s.execute(
            sa.text(
                "INSERT INTO task_run (id, task_id, agent_id, status_key, started_at, "
                "finished_at, outcome, reason_code) VALUES (gen_random_uuid(), :t, :a, "
                "'in_progress', now() - interval '1 minute', now(), 'interrupted', "
                "'context_migration')"
            ),
            {"t": str(task_id), "a": str(agent_id)},
        )

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        for _ in range(3):
            await add_migration(s, task.id)
        await s.commit()
        assert await stage_migrations(s, task) == 3
        task.runs_reset_at = sa.func.now()
        await s.commit()
        await s.refresh(task)
        assert await stage_migrations(s, task) == 0
        await s.execute(
            sa.text(
                "INSERT INTO task_run (id, task_id, agent_id, status_key, started_at, "
                "finished_at, outcome, reason_code) VALUES (gen_random_uuid(), :t, :a, "
                "'in_progress', now() + interval '1 second', now() + interval '2 second', "
                "'interrupted', 'context_migration')"
            ),
            {"t": str(task.id), "a": str(agent_id)},
        )
        await s.commit()
        assert await stage_migrations(s, task) == 1
