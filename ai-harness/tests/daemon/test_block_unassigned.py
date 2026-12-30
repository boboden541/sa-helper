"""Блокировка «нет назначенного агента» решает по классу стадии (kind) из
flow, а не по зашитым статусам (решение владельца 09.12.2026): агентские
стадии — work/review/acceptance; пользовательские терминальные статусы
(например «Завершено» после «Готово») и неклассифицированные не блокируются."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task

from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


async def _blocked_reason(maker, code: str) -> str | None:
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        return task.blocked_reason if task.status_key == "blocked" else None


async def test_agent_stage_without_agent_gets_blocked(_test_db):
    """Задача на агентской стадии (kind=work) без назначенного агента —
    блокируется (ФТ-ah-63)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        # снять назначение на in_progress: остался только todo
        await s.execute(sa.text("DELETE FROM assignment WHERE status_key = 'in_progress'"))
        await s.commit()
    blocked = await daemon._block_unassigned(s)

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "blocked"
        reason = task.blocked_reason or ""
        assert "не назначен ни один агент" in reason
        assert "in_progress" not in reason, "подпись этапа из схемы, а не ключ"
    assert blocked >= 1


async def test_user_terminal_status_is_not_blocked(_test_db):
    """Пользовательский терминальный статус («Завершено» после «Готово»,
    kind не задан) — не агентская стадия: AUTO_BLOCK не срабатывает.
    Регрессия 09.12.2026: 11 задач были заблокированы демоном."""
    agent_id, code = await _ready_task(_test_db, status="in_testing")
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        # пользовательский терминальный статус без kind + ребро done → него
        await s.execute(
            sa.text(
                "INSERT INTO flow_status (id, flow_version_id, status_key, label, "
                "position, is_terminal) "
                "SELECT gen_random_uuid(), fv.id, 'custom_done', 'Завершено', 90, true "
                "FROM flow_version fv JOIN task_type tt ON tt.id = fv.task_type_id "
                "WHERE tt.key = 'common_task' AND fv.is_current"
            )
        )
        await s.execute(
            sa.text(
                "INSERT INTO flow_transition (id, flow_version_id, from_status, to_status, "
                "runner, display) "
                "SELECT gen_random_uuid(), fv.id, 'done', 'custom_done', 'human', '' "
                "FROM flow_version fv JOIN task_type tt ON tt.id = fv.task_type_id "
                "WHERE tt.key = 'common_task' AND fv.is_current"
            )
        )
        await s.execute(
            sa.text("UPDATE task SET status_key = 'custom_done' WHERE code = :c"),
            {"c": code},
        )
        # неклассифицированный статус не считается агентским, но назначения на
        # in_testing из _ready_task могли остаться — убираем, чтобы проверка
        # была честной (задача стоит на custom_done, не на in_testing)
        await s.execute(sa.text("DELETE FROM assignment WHERE status_key <> 'todo'"))
        await s.commit()

    await daemon._block_unassigned(s)

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "custom_done", "терминальный статус не блокируется"
        assert task.blocked_reason is None


async def test_decomposition_stage_is_not_blocked(_test_db):
    """todo (kind=decomposition) — не агентская стадия: без назначенного
    декомпозитора задача не блокируется (прежнее поведение сохранено)."""
    agent_id, code = await _ready_task(_test_db, status="todo")
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        await s.execute(sa.text("DELETE FROM assignment WHERE status_key <> 'todo'"))
        await s.commit()

    await daemon._block_unassigned(s)

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "todo", "стадия декомпозиции не блокируется"


async def test_tick_unblock_does_not_crash_on_open_blocker(_test_db):
    """Регрессия 10.12.2026: ветка «есть открытые blocked_by» выполнялась
    впервые, когда появилась blocked-задача со связями — latent await-баг
    (coroutine.scalar_one) валил весь тик демона."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        await s.execute(
            sa.text(
                "UPDATE task SET status_key='blocked', blocked_rule='LINKS', "
                "blocked_reason='blocked by AH-999' WHERE code = :c"
            ),
            {"c": code},
        )
        # открытый блокер: связь на незакрытую задачу-соседа
        other = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-999', t.id, 'Блокер', '', 'todo', "
                    "fv.id, 'low', u.id FROM project p, task_type t, flow_version fv, "
                    "\"user\" u WHERE p.mnemonic='AH' AND t.key='common_task' "
                    "AND fv.task_type_id=t.id AND fv.is_current AND u.name='Алексей' "
                    "RETURNING id"
                )
            )
        ).scalar_one()
        me = (
            await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
        ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO task_relation (id, from_task, to_task, kind) "
                "VALUES (gen_random_uuid(), :me, :other, 'blocked_by')"
            ),
            {"me": str(me), "other": str(other)},
        )
        await s.commit()
        # не должно упасть: latent await-баг валил весь тик
        await daemon._tick_unblock(s)
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "blocked", "открытый блокер — задача не двигается"
