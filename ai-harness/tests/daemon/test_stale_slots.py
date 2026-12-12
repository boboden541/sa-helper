"""Зависшие слоты запусков (AH-305, инцидент 11.12.2026): записи daemon._active/
_runs, пережившие завершение/отмену/остановку прогона, молча глушали очередь —
len(_active) >= daemon.max_parallel давал break в _launch_ready без единой записи
в логе (launched: 0 тик за тиком), лечилось только рестартом контейнера.

Герметичность — по образцу test_tick_stops.py: свой движок на цикле теста,
живые сопрограммы сажаются прямо в daemon._active (раннер не участвует),
посаженные таски гасятся в конце каждого теста.
"""

from __future__ import annotations

import asyncio

import pytest
import sqlalchemy as sa

from daemon.runner.reservation import reserve_task
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

_CFG = {
    "daemon.max_attempts": "3",
    "daemon.max_parallel": "4",
    "daemon.timeout_start_seconds": "300",
    "daemon.timeout_work_seconds": "1800",
    "daemon.retry_pauses_minutes": "1,5,15",
    "agents.tools_dir": "",
}

# слот без строки прогона в БД (ветка «task_run не существует» свипа)
_FAKE_RUN_ID = "00000000-0000-0000-0000-000000000001"


class _StalledRunner:
    """Раннер-заглушка: агент «работает», пока тест не погасит посаженную таску."""

    can_deliver_stop = False

    async def run(self, req):
        await asyncio.sleep(300)


async def _noop():
    return


async def _body_forever():
    await asyncio.sleep(300)


def _sibling_task_sql(code: str):
    """INSERT соседней задачи-кандидата (in_progress, проект AH) — по образцу
    _ready_task: она сама делает TRUNCATE, вторую задачу создаём вручную."""
    return sa.text(
        "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
        "status_key, flow_version_id, priority, author_id) "
        "SELECT gen_random_uuid(), p.id, :code, t.id, 'Т', '', 'in_progress', fv.id, "
        "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
        "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id = t.id "
        "AND fv.is_current AND u.name='Алексей' RETURNING id"
    ).params(code=code)


def _plant(daemon: Daemon, run_id: str, code: str, agent_id, task: asyncio.Task) -> None:
    """Посадка слота как в launch.py:399-409 (раннер не участвует)."""
    daemon._active[run_id] = task
    daemon._runs[run_id] = {
        "task_code": code,
        "status_key": "in_progress",
        "agent_id": str(agent_id),
    }


async def test_cancel_during_preparation_leaves_stale_slot(_test_db):
    """Характеризация утечки (п.1 чеклиста): отмена прогона (CancelledError) в
    фазе подготовки _run_task (например «Работа остановлена человеком» посреди
    worktree-sync) НЕ чистит слоты — чистка вложена в except Exception (run.py),
    а CancelledError — BaseException, обработчик её не проходит.

    _run_task вызван НАПРЯМУЮ, мимо внешнего гаранта чистки уровня посадки
    (_go в launch.py): тест закрепляет контракт «слот освобождает уровень
    посадки», а не внутренние чистки run.py."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)

    async def _cancel_mid_preparation(session, task_):
        raise asyncio.CancelledError()

    daemon._ensure_worktree = _cancel_mid_preparation
    async with maker() as s:
        task_id = (
            await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
        ).scalar_one()
        run_id = await reserve_task(s, task_id, agent_id, "in_progress")
    assert run_id
    t = asyncio.create_task(daemon._run_task(code, agent_id, "in_progress", dict(_CFG), run_id))
    _plant(daemon, run_id, code, agent_id, t)
    try:
        with pytest.raises(asyncio.CancelledError):
            await t
        # утечка: слот и учёт остались навсегда — len(_active) >= max_parallel
        # глушит очередь молча, пока контейнер не перезапустят
        assert daemon._active.get(run_id) is t
        assert run_id in daemon._runs
    finally:
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)


async def test_cancel_during_preparation_releases_slot(_test_db):
    """Гарантированная чистка (п.2 чеклиста): ЛЮБОЙ исход прогона через посадку
    (_launch_ready → _go) вычищает _active/_runs — включая отмену в фазе
    подготовки, которая раньше оставляла слот навсегда."""
    agent_id, _code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)

    async def _cancel_mid_preparation(session, task_):
        raise asyncio.CancelledError()

    daemon._ensure_worktree = _cancel_mid_preparation
    async with maker() as s:
        launched = await daemon._launch_ready(s, dict(_CFG))
    assert launched == 1
    run_id, t = next(iter(daemon._active.items()))
    with pytest.raises(asyncio.CancelledError):
        await t
    # слот освобождён на любом исходе — max_parallel доступен следующим запускам
    assert run_id not in daemon._active
    assert run_id not in daemon._runs


async def test_sweep_reaps_dead_slots(_test_db):
    """Свип-страховка (п.3 чеклиста): записи _active/_runs, чья asyncio-таска
    уже done(), чей task_run в БД закрыт (finished_at) или не существует,
    вычищаются шагом тика; живой прогон остаётся. _touch_active не пульсирует
    мёртвые записи (иначе heartbeat-свип зомби не забирает никогда)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)

    rid_finished = rid_done = None
    async with maker() as s:
        task_id = (
            await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
        ).scalar_one()
        rid_live = await reserve_task(s, task_id, agent_id, "in_progress")
    # соседние задачи для мёртвых слотов (эксклюзивный резерв — свой на задачу)
    for sibling in ("AH-991", "AH-992"):
        async with maker() as s:
            sid = (await s.execute(_sibling_task_sql(sibling))).scalar_one()
            await s.commit()
        async with maker() as s:
            rid = await reserve_task(s, sid, agent_id, "in_progress")
            if sibling == "AH-991":
                rid_done = rid
            else:
                rid_finished = rid
    assert rid_live and rid_done and rid_finished
    async with maker() as s:
        await s.execute(
            sa.text("UPDATE task_run SET finished_at = now() WHERE id = :r"),
            {"r": rid_finished},
        )
        await s.commit()

    t_done = asyncio.get_running_loop().create_task(_noop())
    await t_done  # таска гарантированно завершилась — слот остался (инцидентное состояние)
    t_live = asyncio.get_running_loop().create_task(_body_forever())
    t_finished = asyncio.get_running_loop().create_task(_body_forever())
    t_missing = asyncio.get_running_loop().create_task(_body_forever())
    _plant(daemon, rid_done, "AH-991", agent_id, t_done)
    _plant(daemon, rid_finished, "AH-992", agent_id, t_finished)
    _plant(daemon, _FAKE_RUN_ID, code, agent_id, t_missing)  # строки прогона нет вовсе
    _plant(daemon, rid_live, code, agent_id, t_live)

    # пульс не поддерживает мёртвые записи: done-слот не пульсируется
    async with maker() as s:
        await s.execute(
            sa.text(
                "UPDATE task_run SET heartbeat_at = now() - interval '310 seconds' "
                "WHERE id = :r"
            ),
            {"r": rid_done},
        )
        await s.commit()
        await daemon._touch_active(s)
        beats = await s.execute(
            sa.text(
                "SELECT id::text, heartbeat_at > now() - interval '30 seconds' "
                "FROM task_run WHERE id = ANY(:rids)"
            ),
            {"rids": [rid_live, rid_done]},
        )
    beats = {r[0]: r[1] for r in beats.all()}
    assert beats[rid_live] is True  # живой прогон пульсируется
    assert beats[rid_done] is False  # done-слот — нет (иначе heartbeat-свип зомби не забирает)

    # свип: done-таска, закрытый в БД и несуществующий прогоны — вычищены
    async with maker() as s:
        reaped = await daemon._sweep_stale_slots(s)
    assert reaped == 3
    for rid in (rid_done, rid_finished, _FAKE_RUN_ID):
        assert rid not in daemon._active
        assert rid not in daemon._runs
    # живой слот свип не трогает
    assert daemon._active.get(rid_live) is t_live
    assert rid_live in daemon._runs

    for t in (t_live, t_finished, t_missing):
        t.cancel()
    await asyncio.gather(t_live, t_finished, t_missing, return_exceptions=True)


async def test_stuck_slots_raise_notification(_test_db):
    """Наблюдаемость (п.4 чеклиста): len(_active) >= max_parallel N тиков
    подряд при отсутствии живых task_run в БД — уведомление «слоты запусков
    зависли»; живые прогоны не алертят; повтор в окне троттлинга не плодит
    дубли."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    cfg = {"daemon.max_parallel": "1"}

    # зомби-слот: сопрограмма жива (не done), прогон в БД уже закрыт.
    # Шаг алерта вызывается напрямую (юнит-уровень): состояние «свип сам
    # не сработал» тоже должно быть видено
    async with maker() as s:
        task_id = (
            await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
        ).scalar_one()
        rid = await reserve_task(s, task_id, agent_id, "in_progress")
        await s.execute(
            sa.text("UPDATE task_run SET finished_at = now() WHERE id = :r"), {"r": rid}
        )
        await s.commit()
    t = asyncio.get_running_loop().create_task(_body_forever())
    _plant(daemon, rid, code, agent_id, t)

    # порог не достигнут — алерта нет; на N-м тике — уведомление
    fired = []
    for _ in range(3):
        async with maker() as s:
            fired.append(await daemon._tick_stuck_slots(s, cfg))
    assert fired == [False, False, True]
    async with maker() as s:
        n = (
            await s.execute(
                sa.text(
                    "SELECT count(*) FROM notification WHERE event_key = 'stuck_slots' "
                    "AND resolved_at IS NULL"
                )
            )
        ).scalar_one()
    assert n == 1
    # троттлинг (по образцу flap-watch): окно не вышло — дубля нет
    async with maker() as s:
        assert await daemon._tick_stuck_slots(s, cfg) is False
    async with maker() as s:
        n = (
            await s.execute(
                sa.text("SELECT count(*) FROM notification WHERE event_key = 'stuck_slots'")
            )
        ).scalar_one()
    assert n == 1

    # живой прогон не алертит: слот тот же, но task_run в БД жив
    daemon2 = Daemon(maker, runner=None)
    async with maker() as s:
        await s.execute(
            sa.text("UPDATE task_run SET finished_at = NULL WHERE id = :r"), {"r": rid}
        )
        await s.commit()
    t2 = asyncio.get_running_loop().create_task(_body_forever())
    _plant(daemon2, rid, code, agent_id, t2)
    fired2 = []
    for _ in range(5):
        async with maker() as s:
            fired2.append(await daemon2._tick_stuck_slots(s, cfg))
    assert fired2 == [False] * 5
    t.cancel()
    t2.cancel()
    await asyncio.gather(t, t2, return_exceptions=True)


async def test_launch_recovers_after_stuck_slots(_test_db):
    """Сквозной регресс сценария инцидента (п.5 чеклиста): очередь, задавленная
    зависшими слотами при max_parallel=1, молчит (launched == 0 — break без
    единой записи в логе); после свипа _launch_ready запускает кандидата на
    первом же тике (launched > 0)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        await s.execute(_sibling_task_sql("AH-993"))
        await s.commit()
    daemon = Daemon(maker, runner=_StalledRunner())
    cfg = dict(_CFG, **{"daemon.max_parallel": "1"})

    # инцидентное состояние: слот-зомби (таска давно завершена) занимает лимит
    t_zombie = asyncio.get_running_loop().create_task(_noop())
    await t_zombie
    _plant(daemon, _FAKE_RUN_ID, code, agent_id, t_zombie)

    async with maker() as s:
        assert await daemon._launch_ready(s, dict(cfg)) == 0  # молчаливый стоп очереди
    async with maker() as s:
        assert await daemon._sweep_stale_slots(s) == 1  # зомби вычищен
    async with maker() as s:
        launched = await daemon._launch_ready(s, dict(cfg))
    assert launched >= 1  # очередь движется на первом же тике после свипа

    # уборка: гасим посаженные демоном таски, чтобы соединения пула закрылись
    for t in list(daemon._active.values()):
        t.cancel()
    await asyncio.gather(*daemon._active.values(), return_exceptions=True)
