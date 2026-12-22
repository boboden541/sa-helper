"""Шаг тика «остановка прогонов» (СТ FNR_17 §4.3.1, AH-286): разметка трёх зон
(глобальная пауза / пауза проекта / project_deleting), срок ожидания
daemon.stop_grace_seconds, принудительная остановка, время фактической остановки
по выходу сопрограммы, очистка прогона с запросом по потере пульса.

Герметичность — по образцу test_pause_freeze.py: свой движок на цикле теста,
живые сопрограммы сажаются прямо в daemon._active (раннер не участвует),
dispose + terminate idle-in-transaction в finally.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import sqlalchemy as sa
from repository.models import Task, TaskQuestion, TaskRun
from sqlalchemy.ext.asyncio import create_async_engine

from daemon.config import load_daemon_settings, stop_grace_seconds
from daemon.runner.reservation import reserve_task
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

_DEFAULT_URL = "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"


class _DeliveryRunner:
    """Заглушка раннера С доставкой команды остановки (контракт AH-287):
    grace-ветки шага различают раннеры по can_deliver_stop (СТ §4.3.1.2 п.7)."""

    can_deliver_stop = True


def _test_url() -> str:
    return os.environ.get("TEST_DATABASE_URL", _DEFAULT_URL)


def _admin_url() -> str:
    return _test_url().replace("+asyncpg", "").rsplit("/", 1)[0] + "/ai_harness"


def _db_name() -> str:
    return _test_url().rsplit("/", 1)[-1]


async def _run_step(daemon: Daemon, maker, cfg: dict | None = None) -> tuple[int, int]:
    """Прямой вызов шага (юнит-уровень, как _sweep_dead_runs в test_heartbeat_retry)."""
    async with maker() as s:
        if cfg is None:
            cfg = await load_daemon_settings(s)
        return await daemon._tick_stops(s, cfg)


async def _agent_id(maker, name: str = "Разработчик") -> str:
    async with maker() as s:
        return str(
            (
                await s.execute(sa.text('SELECT id FROM "user" WHERE name = :n'), {"n": name})
            ).scalar_one()
        )


async def _task_in_project(eng, mnemonic: str, code: str) -> str:
    """Задача in_progress в проекте mnemonic (проект создаётся при отсутствии)."""
    async with _maker(eng)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO project (id, name, mnemonic, path) "
                "VALUES (gen_random_uuid(), :n, :m, '/tmp') ON CONFLICT (mnemonic) DO NOTHING"
            ),
            {"n": f"Проект {mnemonic}", "m": mnemonic},
        )
        task_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, :code, tt.id, 'Т', '', 'in_progress', "
                    "fv.id, 'medium', u.id FROM project p, task_type tt, flow_version fv, "
                    "\"user\" u WHERE p.mnemonic = :m AND tt.key = 'common_task' "
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "AND u.name = 'Алексей' RETURNING id"
                ),
                {"m": mnemonic, "code": code},
            )
        ).scalar_one()
        await s.commit()
        return str(task_id)


async def _make_run(eng, code: str, agent_id: str) -> tuple[str, str]:
    """Эксклюзивный резерв задачи (reserved_by наблюдаем) → (task_id, run_id)."""
    async with _maker(eng)() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        run_id = await reserve_task(s, task.id, agent_id, "in_progress", mode="exclusive")
        assert run_id, "резерв не взят"
        return str(task.id), str(run_id)


def _plant(daemon: Daemon, run_id: str, code: str, agent_id: str, exit_delay: float = 0.0):
    """Живая сопрограмма прогона прямо в daemon._active: шаг останавливает
    сопрограмму, раннер не участвует (СТ §4.3.1.2 п.9)."""

    async def _body():
        try:
            await asyncio.sleep(300)
        finally:
            if exit_delay:
                await asyncio.sleep(exit_delay)

    t = asyncio.get_running_loop().create_task(_body())
    daemon._active[run_id] = t
    daemon._runs[run_id] = {"task_code": code, "status_key": "in_progress", "agent_id": agent_id}
    return t


async def _open_question(eng, task_id: str, run_id: str) -> None:
    async with _maker(eng)() as s:
        s.add(
            TaskQuestion(
                task_id=uuid.UUID(task_id), run_id=uuid.UUID(run_id), question="Продолжить?"
            )
        )
        await s.commit()


async def _backdate_request(eng, run_id: str, seconds: int) -> None:
    async with _maker(eng)() as s:
        await s.execute(
            sa.text(
                "UPDATE task_run SET stop_requested_at = now() - make_interval(secs => :s) "
                "WHERE id = :r"
            ),
            {"s": seconds, "r": uuid.UUID(run_id)},
        )
        await s.commit()


async def _set_flag(maker, key: str, value: str) -> None:
    async with maker() as s:
        await s.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES (:k, :v) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"k": key, "v": value},
        )
        await s.commit()


async def _pause_project(eng, mnemonic: str, on: bool = True) -> None:
    async with _maker(eng)() as s:
        # CHECK ck_project_pause_state: paused = true требует paused_at
        await s.execute(
            sa.text(
                "UPDATE project SET paused = :p, "
                "paused_at = CASE WHEN :p THEN now() ELSE NULL END WHERE mnemonic = :m"
            ),
            {"p": on, "m": mnemonic},
        )
        await s.commit()


async def _set_deleting(eng, run_id: str, on: bool = True) -> None:
    async with _maker(eng)() as s:
        await s.execute(
            sa.text("UPDATE task_run SET project_deleting = :v WHERE id = :r"),
            {"v": on, "r": uuid.UUID(run_id)},
        )
        await s.commit()


async def _finish(eng, daemon: Daemon | None, maker_reset) -> None:
    """Отменить посаженные сопрограммы, dispose движка, убить idle-in-transaction,
    сбросить флаги пауз (гигиена соседних тестов)."""
    if daemon is not None and daemon._active:
        for t in list(daemon._active.values()):
            t.cancel()
        await asyncio.gather(*daemon._active.values(), return_exceptions=True)
    await eng.dispose()
    conn = await asyncpg.connect(_admin_url())
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid() "
            "AND state = 'idle in transaction'",
            _db_name(),
        )
    finally:
        await conn.close()
    async with maker_reset() as s:
        await s.execute(
            sa.text("UPDATE app_setting SET value = 'false' WHERE key = 'daemon.paused'")
        )
        # paused_at вместе с paused: CHECK ck_project_pause_state
        await s.execute(sa.text("UPDATE project SET paused = false, paused_at = NULL"))
        await s.commit()


async def _run_row(maker, run_id: str) -> TaskRun:
    async with maker() as s:
        return (
            await s.execute(sa.select(TaskRun).where(TaskRun.id == uuid.UUID(run_id)))
        ).scalar_one()


async def _chronicles(maker, task_id: str) -> list[str]:
    async with maker() as s:
        return (
            (
                await s.execute(
                    sa.text("SELECT message FROM chronicle WHERE task_id = :t"),
                    {"t": uuid.UUID(task_id)},
                )
            )
            .scalars()
            .all()
        )


# ---------------------------------------------------------------- AC-4.3.1.1


async def test_project_pause_marks_only_own_runs(_test_db):
    """Пауза проекта при двух прогонах: запрос только у своего + хроника."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, ah_code = await _ready_task(_test_db)
        await _task_in_project(eng, "ZZ", "ZZ-1")
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        tid_ah, run_ah = await _make_run(eng, ah_code, agent)  # вне паузного проекта
        tid_zz, run_zz = await _make_run(eng, "ZZ-1", agent)  # в паузном ZZ
        await _pause_project(eng, "ZZ", True)

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 1 and stopped == 0  # _DeliveryRunner: срок 180 не истёк
        r_ah = await _run_row(maker, run_ah)
        r_zz = await _run_row(maker, run_zz)
        assert r_ah.stop_requested_at is None, "чужому прогону запрос не ставится"
        assert r_zz.stop_requested_at is not None
        assert r_zz.stopped_at is None
        chron_zz = await _chronicles(maker, tid_zz)
        assert any("Работа остановлена человеком: пауза проекта ZZ" in m for m in chron_zz), (
            f"хроника паузы проекта: {chron_zz}"
        )
        assert await _chronicles(maker, tid_ah) == []
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ---------------------------------------------------------------- AC-4.3.1.2


async def test_global_pause_marks_all_non_chat_runs(_test_db):
    """Глобальная пауза: запрос у всех не-чат прогонов; чат-боту (Eve) — нет."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code_1 = await _ready_task(_test_db)
        await _task_in_project(eng, "AH", "AH-STOP-2")
        agent = await _agent_id(maker)
        eve = await _agent_id(maker, "Eve")
        daemon = Daemon(maker, _DeliveryRunner())
        _, run_1 = await _make_run(eng, code_1, agent)
        _, run_eve = await _make_run(eng, "AH-STOP-2", eve)
        await _set_flag(maker, "daemon.paused", "true")

        requested, _stopped = await _run_step(daemon, maker)

        assert requested == 1, "чат-бот не входит в зону"
        r1 = await _run_row(maker, run_1)
        re_ = await _run_row(maker, run_eve)
        assert r1.stop_requested_at is not None
        assert re_.stop_requested_at is None, "прогону чат-бота запроса нет"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ---------------------------------------------------------------- AC-4.3.1.3


async def test_runner_without_delivery_stops_same_tick(_test_db):
    """Раннер без доставки: остановка в тот же тик — stopped_at, «прерван»/paused,
    попытка не выросла, резерв снят, открытый вопрос закрыт."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        from daemon.runner.fake_runner import FakeRunner

        daemon = Daemon(maker, FakeRunner())  # can_deliver_stop = False
        task_id, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _open_question(eng, task_id, run_id)
        await _set_flag(maker, "daemon.paused", "true")  # зона: глобальная пауза

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 1 and stopped == 1
        run = await _run_row(maker, run_id)
        assert run.stopped_at is not None
        assert run.finished_at is not None
        assert run.outcome == "interrupted"
        assert run.reason_code == "paused"
        async with maker() as s:
            task = (
                await s.execute(sa.select(Task).where(Task.id == uuid.UUID(task_id)))
            ).scalar_one()
            assert task.reserved_by is None, "резерв снят"
            assert task.retry_count == 0, "попытка не списана"
            q_status = (
                await s.execute(
                    sa.text("SELECT status FROM task_question WHERE run_id = :r"),
                    {"r": uuid.UUID(run_id)},
                )
            ).scalar_one()
        assert q_status == "open", "вопрос переживает прогон (решение владельца 22.12)"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ---------------------------------------------------------------- AC-4.3.1.4


async def test_grace_expiry_forces_stop(_test_db):
    """Срок 5 с и молчащий агент: свежий запрос живёт; запрос старше 5 с —
    принудительная остановка следующим тиком."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        _, run_id = await _make_run(eng, code, agent)
        t1 = _plant(daemon, run_id, code, agent)
        await _set_flag(maker, "daemon.paused", "true")  # зона: глобальная пауза
        async with maker() as s:
            cfg = await load_daemon_settings(s)
        cfg["daemon.stop_grace_seconds"] = "5"

        await _run_step(daemon, maker, cfg)  # тик 1: запрос свежий — живёт
        run = await _run_row(maker, run_id)
        assert run.stop_requested_at is not None
        assert run.finished_at is None, "в срок ожидания прогон не трогается"

        # первый «агент» завершился сам; сажаем нового — запрос стареет
        t1.cancel()
        await asyncio.gather(t1, return_exceptions=True)
        await _backdate_request(eng, run_id, 6)
        _plant(daemon, run_id, code, agent)
        requested, stopped = await _run_step(daemon, maker, cfg)  # тик 2: срок истёк
        assert requested == 0 and stopped == 1
        run = await _run_row(maker, run_id)
        assert run.stopped_at is not None
        assert run.outcome == "interrupted" and run.reason_code == "paused"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ---------------------------------------------------------------- AC-4.3.1.5


async def test_stopped_at_after_finally_delay(_test_db):
    """Время остановки — момент РЕАЛЬНОГО выхода сопрограммы: задержка в блоке
    завершения попадает в stopped_at (не раньше запроса)."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        _, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent, exit_delay=0.3)
        await _set_flag(maker, "daemon.paused", "true")  # зона: глобальная пауза
        async with maker() as s:
            cfg = await load_daemon_settings(s)
        cfg["daemon.stop_grace_seconds"] = "0"  # сразу принудительно

        await _run_step(daemon, maker, cfg)

        run = await _run_row(maker, run_id)
        assert run.stopped_at is not None and run.stop_requested_at is not None
        delay = (run.stopped_at - run.stop_requested_at).total_seconds()
        assert delay >= 0.29, f"stopped_at должен учесть задержку finally, got {delay:.3f}s"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ------------------------------------------------------------ AC-4.3.1.7/11


async def test_heartbeat_lost_with_request_no_attempt_burn(_test_db):
    """Потеря пульса: прогон С запросом — очистка без списания попытки
    («прерван»/paused, stopped_at, вопрос закрыт); БЕЗ запроса — как раньше."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code_1 = await _ready_task(_test_db)
        await _task_in_project(eng, "AH", "AH-STOP-3")
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        tid_1, run_1 = await _make_run(eng, code_1, agent)
        tid_2, run_2 = await _make_run(eng, "AH-STOP-3", agent)
        await _open_question(eng, tid_1, run_1)
        # запрос есть только у первого; пульс потерян у обоих; в _active никого
        async with maker() as s:
            await s.execute(
                sa.text("UPDATE task_run SET stop_requested_at = now() WHERE id = :r"),
                {"r": uuid.UUID(run_1)},
            )
            await s.execute(
                sa.text("UPDATE task_run SET heartbeat_at = now() - interval '310 seconds'")
            )
            await s.commit()

        lost = None
        async with maker() as s:
            lost = await daemon._sweep_dead_runs(s, {})
        assert lost == 2

        r1 = await _run_row(maker, run_1)
        assert r1.outcome == "interrupted" and r1.reason_code == "paused"
        assert r1.stopped_at is not None
        r2 = await _run_row(maker, run_2)
        assert r2.outcome == "failed" and r2.stopped_at is None
        async with maker() as s:
            counts = (
                await s.execute(sa.text("SELECT code, retry_count FROM task ORDER BY code"))
            ).all()
            by_code = {c: n for c, n in counts}
            assert by_code[code_1] == 0, "попытка с запросом не списывается"
            assert by_code["AH-STOP-3"] == 1, "без запроса попытка списывается"
            q = (
                await s.execute(
                    sa.text("SELECT status FROM task_question WHERE run_id = :r"),
                    {"r": uuid.UUID(run_1)},
                )
            ).scalar_one()
        assert q == "open"  # вопрос переживает прогон (решение владельца 22.12)
        chron = await _chronicles(maker, tid_1)
        assert any("очисткой" in m and "попытка не списана" in m for m in chron), (
            f"хроника очистки с запросом: {chron}"
        )
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ---------------------------------------------------------------- AC-4.3.1.8


async def test_zero_grace_stops_same_tick(_test_db):
    """Параметр 0: принудительная остановка в тот же тик (даже с доставкой)."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        _, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _set_flag(maker, "daemon.paused", "true")  # зона: глобальная пауза
        async with maker() as s:
            cfg = await load_daemon_settings(s)
        cfg["daemon.stop_grace_seconds"] = "0"

        requested, stopped = await _run_step(daemon, maker, cfg)

        assert requested == 1 and stopped == 1
        run = await _run_row(maker, run_id)
        assert run.stopped_at is not None
        assert run.outcome == "interrupted" and run.reason_code == "paused"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ---------------------------------------------------------------- AC-4.3.1.9


async def test_step_runs_on_global_pause(_test_db):
    """Шаг выполняется на глобальной паузе (полный tick()): запрос + остановка."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        from daemon.runner.fake_runner import FakeRunner

        daemon = Daemon(maker, FakeRunner())
        _, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _set_flag(maker, "daemon.paused", "true")

        summary = await daemon.tick()

        assert summary["paused"] is True
        assert summary["stop_requested"] == 1
        assert summary["stopped"] == 1
        run = await _run_row(maker, run_id)
        assert run.stop_requested_at is not None
        assert run.outcome == "interrupted" and run.reason_code == "paused"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# --------------------------------------------------------------- AC-4.3.1.10


def test_broken_grace_value_falls_back():
    """Нечисловое/отрицательное/пустое значение — дефолт 180; 0 — сразу."""
    assert stop_grace_seconds({"daemon.stop_grace_seconds": "180"}) == 180
    assert stop_grace_seconds({"daemon.stop_grace_seconds": "5"}) == 5
    assert stop_grace_seconds({"daemon.stop_grace_seconds": "0"}) == 0
    assert stop_grace_seconds({"daemon.stop_grace_seconds": "abc"}) == 180
    assert stop_grace_seconds({"daemon.stop_grace_seconds": "-5"}) == 180
    assert stop_grace_seconds({"daemon.stop_grace_seconds": ""}) == 180
    assert stop_grace_seconds({}) == 180


async def test_broken_grace_value_keeps_tick_alive(_test_db):
    """Мусор в параметре не роняет тик: свежий запрос не останавливается (180 с)."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        _, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _set_flag(maker, "daemon.paused", "true")  # зона: глобальная пауза
        async with maker() as s:
            cfg = await load_daemon_settings(s)
        cfg["daemon.stop_grace_seconds"] = "abc"

        requested, stopped = await _run_step(daemon, maker, cfg)

        assert requested == 1 and stopped == 0, "свежий запрос живёт при дефолтном сроке"
        run = await _run_row(maker, run_id)
        assert run.finished_at is None and run.stopped_at is None
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ------------------------------------------------------- правило 8 (СТ 12.8)


async def test_deleting_flag_stops_without_grace(_test_db):
    """project_deleting: запрос с причиной «удаление проекта» и остановка
    в тот же тик — срок ожидания не применяется."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        task_id, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _set_deleting(eng, run_id, True)

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 1 and stopped == 1
        run = await _run_row(maker, run_id)
        assert run.stopped_at is not None
        assert run.outcome == "interrupted" and run.reason_code == "paused"
        chron = await _chronicles(maker, task_id)
        assert any("Работа остановлена человеком: удаление проекта AH" in m for m in chron)
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ------------------------------------------------------ правило 11 (СТ 12.11)


async def test_foreign_run_with_request_not_forced(_test_db):
    """Прогон с запросом не из этого демона (пульс живой): шаг не трогает."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        agent = await _agent_id(maker)
        daemon = Daemon(maker, _DeliveryRunner())
        _, run_id = await _make_run(eng, code, agent)
        await _backdate_request(eng, run_id, 600)  # чужой запрос, срок давно истёк

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 0, "повторная разметка не дублирует запрос"
        assert stopped == 0, "чужой прогон принудительно не останавливается"
        run = await _run_row(maker, run_id)
        assert run.finished_at is None and run.stopped_at is None
        assert run.outcome is None
    finally:
        await _finish(eng, daemon, _maker(_test_db))
