"""Гонки паузы и задержка возобновления (СТ FNR_17 §4.4.1, AH-290).

Отчёт применяется полностью только по ОТКРЫТОМУ прогону без запроса на
остановку и вне паузы:
- прогон закрыт до применения (ручной перехват ФТ-ah-32, свип) — отчёт не
  применяется вовсе, запись хроники о неприменённом отчёте (AC-4.4.1.1);
- пауза активна (конвейера/проекта) — отчёт обрабатывается как передача
  работы: чеклист применён, переход/связи/подзадачи нет, код handoff/paused
  (AC-4.4.1.2);
- освобождение резерва не перезаписывает исход/время/код закрытого прогона
  (AC-4.4.1.3);
- пауза между отбором кандидатов и циклом запусков — запусков нет
  (AC-4.4.1.4);
- прогоны, закрытые паузой (handoff/paused), не создают паузу повторного
  запуска и не учитываются счётчиком прогонов — задача стартует на первом
  тике после снятия паузы, 10 остановок паузой без warning/лимита
  (AC-4.4.1.5/6);
- ручной перехват и «прерван» без кода причины — прежняя максимальная пауза
  (ФТ-ah-32, AC-4.4.1.7/8) — охранные тесты: зелёные до и после правок.

Граница СТ §4.4.1.3 «прогон начат в конце цикла» тестом не закрывается:
такой прогон получает запрос на остановку следующим тиком (_mark_stop_requests
размечает только ОТКРЫТЫЕ прогоны) и идёт по пути передачи работы.
"""

from __future__ import annotations

import datetime as dt
import os

import pytest
import sqlalchemy as sa
from repository.models import Assignment
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from daemon.runner.agent_runner import FakeRunner, RunReport
from daemon.scheduler.helpers import _retry_at_from_run
from daemon.scheduler.scheduler import Daemon, _next_retry_at

# та же БД, что у контеста (TEST_DATABASE_URL): своё имя ломает прогон с
# переопределённым URL (хук демона использует собственную базу, 04.11.2026)
URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)
CFG = {"daemon.timeout_start_seconds": "5", "daemon.timeout_work_seconds": "10"}
LAUNCH_CFG = {
    "daemon.max_runs_per_task": "40",
    "daemon.warn_runs_per_task": "20",
    "daemon.max_attempts": "3",
    "daemon.max_parallel": "4",
    "daemon.timeout_start_seconds": "300",
    "daemon.timeout_work_seconds": "1800",
    "daemon.retry_pauses_minutes": "1,5,15",
}

HANDOFF_MD = "# Документ передачи\n\n## Сделано\n- работа в окне паузы\n"


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def _one(eng, sql: str, params: dict | None = None):
    async with _maker(eng)() as s:
        return (await s.execute(sa.text(sql), params or {})).one()


async def _all(eng, sql: str, params: dict | None = None):
    async with _maker(eng)() as s:
        return (await s.execute(sa.text(sql), params or {})).all()


async def _exec(eng, sql: str, params: dict | None = None) -> None:
    async with _maker(eng)() as s:
        await s.execute(sa.text(sql), params or {})
        await s.commit()


async def _reset(eng) -> None:
    """Герметичность: полная чистка операционных таблиц + сброс пауз.
    Dispose — ПОСЛЕДНИМ действием: раньше он был первым, и финальный _reset
    в finally заново открывал pooled-соединения — teardown сессии не мог
    дропнуть базу (ObjectInUseError)."""
    await _exec(
        eng,
        "TRUNCATE task, task_run, task_run_log, task_tag, tag, chronicle, notification, "
        "task_relation, checklist, checklist_item, task_comment, task_assignee, "
        "task_artifact, task_question, assignment RESTART IDENTITY CASCADE",
    )
    await _exec(eng, "UPDATE project SET next_number = 1, paused = false, paused_at = NULL")
    await _exec(
        eng,
        "INSERT INTO app_setting (key, value) VALUES ('daemon.paused', 'false') "
        "ON CONFLICT (key) DO UPDATE SET value = 'false'",
    )
    await eng.dispose()


async def _agent_id(eng):
    """Агент-исполнитель (user_type=agent, не сервисный) — создаёт при нужде."""
    from repository.models import User

    async with _maker(eng)() as s:
        agent = (
            await s.execute(
                sa.select(User.id)
                .where(User.user_type == "agent", User.is_service.is_(False))
                .order_by(User.name)
                .limit(1)
            )
        ).scalar_one_or_none()
        if agent is None:
            user = (
                await s.execute(
                    pg_insert(User).values(name="Разработчик", user_type="agent").returning(User)
                )
            ).scalar_one()
            await s.commit()
            return str(user.id)
        return str(agent)


async def _mk_task(eng, status_key: str = "qa_ready", title: str = "Гонки паузы"):
    """Задача на не-git статусе + назначение агенту (для отборов запусков)."""
    aid = await _agent_id(eng)
    async with _maker(eng)() as s:
        number = (
            await s.execute(
                sa.text(
                    "UPDATE project SET next_number = next_number + 1 "
                    "WHERE mnemonic='AH' RETURNING next_number"
                )
            )
        ).scalar_one()
        code = f"AH-{number - 1}"
        tid, type_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, :c, tt.id, :t, '', :sk, fv.id, 'medium', "
                    "(SELECT id FROM \"user\" WHERE name='Алексей') "
                    "FROM project p, task_type tt, flow_version fv "
                    "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "RETURNING id, task_type_id"
                ),
                {"c": code, "t": title, "sk": status_key},
            )
        ).one()
        await s.execute(
            pg_insert(Assignment)
            .values(task_type_id=type_id, status_key=status_key, user_id=aid)
            .on_conflict_do_nothing()
        )
        await s.commit()
    return aid, code, str(tid)


async def _mk_run(
    eng,
    tid,
    agent,
    status_key: str = "qa_ready",
    *,
    finished: bool = False,
    outcome: str | None = None,
    reason: str | None = None,
    minutes_ago: int = 0,
    attempt: int = 1,
) -> str:
    """Прогон: открытый по умолчанию; finished=True закрывает с исходом/кодом."""
    from repository.models import TaskRun

    async with _maker(eng)() as s:
        run = TaskRun(task_id=tid, agent_id=agent, status_key=status_key, attempt_no=attempt)
        s.add(run)
        await s.flush()
        if finished:
            when = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)
            await s.execute(
                sa.update(TaskRun)
                .where(TaskRun.id == run.id)
                .values(started_at=when, finished_at=when, outcome=outcome, reason_code=reason)
            )
        await s.commit()
        return str(run.id)


async def _mk_checklist_item(eng, tid, status: str = "in_progress") -> None:
    async with _maker(eng)() as s:
        chk = (
            await s.execute(
                sa.text(
                    "INSERT INTO checklist (id, task_id, kind) "
                    "VALUES (gen_random_uuid(), :t, 'developer') RETURNING id"
                ),
                {"t": tid},
            )
        ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO checklist_item (id, checklist_id, position, kind, text, status) "
                "VALUES (gen_random_uuid(), :c, 1, 'item', 'пункт работы', :st)"
            ),
            {"c": chk, "st": status},
        )
        await s.commit()


async def _set_paused(eng, value: str) -> None:
    await _exec(
        eng,
        "INSERT INTO app_setting (key, value) VALUES ('daemon.paused', :v) "
        "ON CONFLICT (key) DO UPDATE SET value = :v",
        {"v": value},
    )


def _report_script(**report_kwargs):
    """Отчёт агента «готов»: переход, чеклист, связь, подзадача, комментарии."""

    def script(req):
        return RunReport(
            status="success",
            summary_md="Готово: работа выполнена, предлагаю переход на ревью.",
            checklist_updates=[
                {
                    "checklist_kind": "developer",
                    "item_position": 1,
                    "new_status": "closed",
                    # FNR-22 4.1.1: «неактуален» от агента — только с причиной
                    "reason": "покрыт соседним пунктом",
                }
            ],
            proposed_transition={"to": "review_ready", "reason": "готово"},
            relations_updates=[
                {"task_code": "AH-999999", "kind": "do_after", "note": "не должен примениться"}
            ],
            tasks_create=[
                {
                    "title": "Подзадача, которой быть не должно",
                    "description_md": "гонка паузы — создание не ожидается",
                    "priority": "high",
                }
            ],
            comments=["комментарий агента из отчёта"],
            **report_kwargs,
        )

    return script


async def _cancel_active(daemon: Daemon) -> None:
    import asyncio

    for t in daemon._active.values():
        t.cancel()
    await asyncio.gather(*daemon._active.values(), return_exceptions=True)


# --- AC-4.4.1.1: отчёт по прогону, закрытому до применения -------------------


async def test_report_of_interrupted_run_not_applied(_test_db, tmp_path):
    """Отчёт прогона, закрытого ручным перехватом до применения (ФТ-ah-32:
    finished_at стоит, стоп-запроса и кода причины нет), не применяется:
    статус/чеклист/связи/подзадачи/комментарии не изменились, запись хроники
    о неприменённом отчёте, строка прогона не перезаписана."""
    eng = create_async_engine(URL)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng)
        run = await _mk_run(eng, tid, aid)
        # ручной перехват: прогон закрыт ДО возврата отчёта
        await _exec(
            eng,
            "UPDATE task_run SET finished_at = now(), outcome = 'interrupted', "
            "detail = 'перехват человеком: гонка' WHERE id = :r",
            {"r": run},
        )
        await _mk_checklist_item(eng, tid)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _exec(eng, "UPDATE project SET path = :p WHERE mnemonic='AH'", {"p": str(repo)})

        daemon = Daemon(_maker(eng), FakeRunner(script=_report_script()))
        await daemon._run_task(code, aid, "qa_ready", CFG, run)

        sk, item = await _one(
            eng,
            "SELECT t.status_key, ci.status FROM task t "
            "LEFT JOIN checklist c ON c.task_id = t.id "
            "LEFT JOIN checklist_item ci ON ci.checklist_id = c.id WHERE t.id = :t",
            {"t": tid},
        )
        assert sk == "qa_ready", "переход из отчёта закрытого прогона не выполняется"
        assert item == "in_progress", "чеклист закрытого прогона не применяется"
        assert await _all(eng, "SELECT id FROM task_relation") == []
        assert await _all(eng, "SELECT code FROM task WHERE id <> :t", {"t": tid}) == []
        assert await _all(eng, "SELECT id FROM task_comment WHERE task_id = :t", {"t": tid}) == []
        # запись хроники о неприменённом отчёте
        chronicle = await _all(eng, "SELECT message FROM chronicle WHERE task_id = :t", {"t": tid})
        assert any("Отчёт не применён" in row[0] for row in chronicle), (
            "нет записи хроники о неприменённом отчёте"
        )
        # строка прогона не перезаписана: исход перехвата и отсутствие кода сохранены
        outcome, reason, finished = await _one(
            eng,
            "SELECT outcome, reason_code, finished_at FROM task_run WHERE id = :r",
            {"r": run},
        )
        assert outcome == "interrupted" and reason is None and finished is not None
    finally:
        await _reset(eng)


# --- AC-4.4.1.2: отчёт при стоящей паузе — передача работы -------------------


async def test_report_under_active_pause_is_handoff(_test_db, tmp_path):
    """Отчёт при уже стоящей глобальной паузе (стоп-запрос ещё не размечен)
    обрабатывается как передача работы: чеклист применён, переход/связи/
    подзадачи нет, код причины handoff, stopped_at не ставится (запроса не
    было — CHECK 0025), резерв снят; в хронике — зона паузы."""
    eng = create_async_engine(URL)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _exec(eng, "UPDATE project SET path = :p WHERE mnemonic='AH'", {"p": str(repo)})
        await _mk_checklist_item(eng, tid)
        await _set_paused(eng, "true")
        run = await _mk_run(eng, tid, aid)

        daemon = Daemon(_maker(eng), FakeRunner())
        daemon.runner = FakeRunner(script=_report_script(handoff_md=HANDOFF_MD))
        await daemon._run_task(code, aid, "qa_ready", CFG, run)

        ver, body = await _one(
            eng,
            "SELECT version, body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
            {"t": tid},
        )
        assert ver == 1 and body == HANDOFF_MD
        sk, item, reserved = await _one(
            eng,
            "SELECT t.status_key, ci.status, t.reserved_by FROM task t "
            "LEFT JOIN checklist c ON c.task_id = t.id "
            "LEFT JOIN checklist_item ci ON ci.checklist_id = c.id WHERE t.id = :t",
            {"t": tid},
        )
        assert sk == "qa_ready", "при паузе переход не выполняется"
        assert item == "closed", "чеклист при паузе применяется"
        assert reserved is None, "резерв снят"
        assert await _all(eng, "SELECT id FROM task_relation") == []
        assert await _all(eng, "SELECT code FROM task WHERE id <> :t", {"t": tid}) == []
        outcome, reason, stopped = await _one(
            eng,
            "SELECT outcome, reason_code, stopped_at FROM task_run WHERE id = :r",
            {"r": run},
        )
        assert outcome == "interrupted" and reason == "handoff"
        assert stopped is None, "stopped_at без стоп-запроса не ставится (CHECK 0025)"
        chronicle = await _all(eng, "SELECT message FROM chronicle WHERE task_id = :t", {"t": tid})
        assert any("пауза конвейера" in row[0] for row in chronicle), (
            "зона паузы должна попасть в хронику"
        )
    finally:
        await _reset(eng)


async def test_report_under_project_pause_is_handoff(_test_db, tmp_path):
    """То же при паузе ПРОЕКТА: запасной документ демона (агент без документа),
    код причины paused, в хронике — «пауза проекта»."""
    eng = create_async_engine(URL)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng)
        repo = tmp_path / "repo2"
        repo.mkdir()
        await _exec(eng, "UPDATE project SET path = :p WHERE mnemonic='AH'", {"p": str(repo)})
        # CHECK ck_project_pause_state: пауза проекта требует paused_at
        await _exec(eng, "UPDATE project SET paused = true, paused_at = now() WHERE mnemonic='AH'")
        run = await _mk_run(eng, tid, aid)

        daemon = Daemon(_maker(eng), FakeRunner())
        daemon.runner = FakeRunner(
            script=lambda req: RunReport(status="failed", summary_md="", outcome_code="no_report")
        )
        await daemon._run_task(code, aid, "qa_ready", CFG, run)

        body = (
            await _one(
                eng,
                "SELECT body_md FROM task_artifact WHERE task_id = :t AND kind='handoff'",
                {"t": tid},
            )
        )[0]
        assert "Составлен демоном" in body
        outcome, reason = await _one(
            eng, "SELECT outcome, reason_code FROM task_run WHERE id = :r", {"r": run}
        )
        assert outcome == "interrupted" and reason == "paused"
        sk = (await _one(eng, "SELECT status_key FROM task WHERE id = :t", {"t": tid}))[0]
        assert sk == "qa_ready"
        chronicle = await _all(eng, "SELECT message FROM chronicle WHERE task_id = :t", {"t": tid})
        assert any("пауза проекта AH" in row[0] for row in chronicle)
    finally:
        await _reset(eng)


# --- AC-4.4.1.3: освобождение резерва не перезаписывает закрытый прогон ------


async def test_release_does_not_overwrite_closed_run(_test_db):
    """release_reservation по run_id не меняет исход/время/код уже закрытого
    прогона (перехват/свип закрыли строку раньше); резерв задачи при этом
    снимается."""
    eng = create_async_engine(URL)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng, status_key="in_progress")
        from daemon.runner.reservation import release_reservation, reserve_task

        # резерв создаёт открытый прогон (частичный индекс uq_task_run_active —
        # второй открытый прогон той же пары задача×агент невозможен)
        async with _maker(eng)() as s:
            run = await reserve_task(s, tid, aid, "in_progress")
        # прогон закрыт свипом: исход/деталь/время уже стоят
        await _exec(
            eng,
            "UPDATE task_run SET finished_at = now(), outcome = 'failed', "
            "detail = 'heartbeat пропал — возврат в очередь' WHERE id = :r",
            {"r": run},
        )
        async with _maker(eng)() as s:
            await release_reservation(
                s,
                tid,
                run,
                "interrupted",
                "работа остановлена (пауза конвейера)",
                reason_code="paused",
            )
        outcome, reason, detail = await _one(
            eng,
            "SELECT outcome, reason_code, detail FROM task_run WHERE id = :r",
            {"r": run},
        )
        assert outcome == "failed", "исход закрытого прогона перезаписан"
        assert reason is None, "код причины закрытого прогона перезаписан"
        assert detail == "heartbeat пропал — возврат в очередь", "деталь перезаписана"
        reserved = (await _one(eng, "SELECT reserved_by FROM task WHERE id = :t", {"t": tid}))[0]
        assert reserved is None, "резерв задачи должен быть снят"
    finally:
        await _reset(eng)


# --- AC-4.4.1.4: пауза между отбором и циклом запусков -----------------------


async def test_pause_between_selection_and_launch_blocks_launch(_test_db, monkeypatch):
    """Гонка «отбор прошёл — паузу поставили»: повторное чтение пауз перед
    циклом запусков не даёт запусков (глобальная пауза). Пауза ставится
    ПОСЛЕ верхнего гейта и чтения снапшота — посреди отбора (патч
    paused_connections), до цикла запусков."""
    eng = create_async_engine(URL)
    daemon = Daemon(_maker(eng), FakeRunner(script=lambda req: RunReport(status="success")))
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng, status_key="in_progress")

        from daemon.runner import circuit

        orig = circuit.paused_connections

        async def paused_mid_selection(session):
            res = await orig(session)
            await _set_paused(eng, "true")  # пауза между отбором и циклом
            return res

        monkeypatch.setattr(circuit, "paused_connections", paused_mid_selection)
        async with _maker(eng)() as s:
            launched = await daemon._launch_ready(s, dict(LAUNCH_CFG))
        assert launched == 0, "пауза между отбором и циклом запусков должна дать 0 запусков"
        runs = await _all(eng, "SELECT id FROM task_run")
        assert runs == [], "резерв/прогон при паузе не занимаются"
        reserved = (await _one(eng, "SELECT reserved_by FROM task WHERE id = :t", {"t": tid}))[0]
        assert reserved is None
    finally:
        await _cancel_active(daemon)
        await _reset(eng)


async def test_project_pause_between_selection_and_launch_blocks_launch(_test_db):
    """Та же гонка для паузы ПРОЕКТА: снапшот тика устарел (standing без
    паузы проекта), повторное чтение флага project.paused запусков не даёт."""
    eng = create_async_engine(URL)
    daemon = Daemon(_maker(eng), FakeRunner(script=lambda req: RunReport(status="success")))
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng, status_key="in_progress")
        await _exec(eng, "UPDATE project SET paused = true, paused_at = now() WHERE mnemonic='AH'")
        async with _maker(eng)() as s:
            # устаревший снапшот: проекта в нём нет — отбор паузу не видит
            launched = await daemon._launch_ready(s, dict(LAUNCH_CFG), standing={})
        assert launched == 0, "пауза проекта между отбором и циклом даёт 0 запусков"
        runs = await _all(eng, "SELECT id FROM task_run")
        assert runs == []
    finally:
        await _cancel_active(daemon)
        await _reset(eng)


# --- AC-4.4.1.5: запуск на первом тике после снятия паузы --------------------


@pytest.mark.parametrize("reason", ["paused", "handoff"])
async def test_handoff_run_launches_on_first_tick_after_pause_lift(_test_db, reason):
    """Задача с последним прогоном, закрытым передачей работы (interrupted +
    handoff/paused), стартует на ПЕРВОМ тике после снятия паузы — пауза
    повторного запуска не создаётся."""
    eng = create_async_engine(URL)
    daemon = Daemon(_maker(eng), runner=None)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng, status_key="in_progress")
        await _mk_run(
            eng,
            tid,
            aid,
            status_key="in_progress",
            finished=True,
            outcome="interrupted",
            reason=reason,
        )
        async with _maker(eng)() as s:
            launched = await daemon._launch_ready(s, dict(LAUNCH_CFG))
        assert launched == 1, (
            f"прогон с кодом {reason} не должен создавать паузу ретрая — запуск на первом тике"
        )
    finally:
        await _cancel_active(daemon)
        await _reset(eng)


# --- AC-4.4.1.6: 10 остановок паузой — без warning и лимита ------------------


async def test_ten_pause_stops_no_cycle_warning_or_limit(_test_db):
    """10 остановок паузой подряд: счётчик прогонов их не учитывает — ни
    предупреждения cycle_not_converging, ни блокировки RUN_LIMIT; задача
    запускается."""
    eng = create_async_engine(URL)
    daemon = Daemon(_maker(eng), runner=None)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng, status_key="in_progress")
        for i in range(10):
            await _mk_run(
                eng,
                tid,
                aid,
                status_key="in_progress",
                finished=True,
                outcome="interrupted",
                reason="paused" if i % 2 else "handoff",
                minutes_ago=60 - i,
                attempt=i + 1,
            )
        cfg = dict(LAUNCH_CFG)
        cfg["daemon.max_runs_per_task"] = "2"
        cfg["daemon.warn_runs_per_task"] = "2"
        async with _maker(eng)() as s:
            launched = await daemon._launch_ready(s, cfg)
        assert launched == 1, "пауз-прогоны не считаются счётчиком — запуск есть"
        sk = (await _one(eng, "SELECT status_key FROM task WHERE id = :t", {"t": tid}))[0]
        assert sk == "in_progress", "лимит прогонов не должен блокировать задачу"
        notes = await _all(
            eng,
            "SELECT id FROM notification WHERE code = :c AND event_key = 'cycle_not_converging'",
            {"c": code},
        )
        assert notes == [], "предупреждение о не сходящемся цикле не поднимается"
    finally:
        await _cancel_active(daemon)
        await _reset(eng)


# --- AC-4.4.1.7/8: прежняя максимальная пауза (охранные тесты) ---------------


async def test_manual_interrupt_keeps_longest_pause(_test_db):
    """ФТ-ah-32 (охранный тест — зелёный до и после AH-290): ручной перехват
    (interrupt usecase, кода причины нет) — максимальная пауза лестницы;
    запуск до её истечения не происходит."""
    eng = create_async_engine(URL)
    daemon = Daemon(_maker(eng), runner=None)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng, status_key="in_progress")
        from repository.models import Task, User
        from usecase.task.runs import interrupt

        from daemon.config import load_daemon_settings
        from daemon.runner.reservation import reserve_task

        async with _maker(eng)() as s:
            # резерв создаёт открытый прогон — перехватываем его
            await reserve_task(s, tid, aid, "in_progress")
            task = (await s.execute(sa.select(Task).where(Task.id == tid))).scalar_one()
            human = (
                await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Алексей'"))
            ).scalar_one()
            await interrupt(s, await s.get(User, human), task, "забираю себе")
            cfg = await load_daemon_settings(s)
            pauses = [int(x) for x in cfg["daemon.retry_pauses_minutes"].split(",")]
            now = dt.datetime.now(dt.timezone.utc)
            nxt = await _next_retry_at(s, tid, "in_progress", cfg)
            assert nxt is not None and nxt > now + dt.timedelta(minutes=pauses[-1] - 1)
        async with _maker(eng)() as s:
            launched = await daemon._launch_ready(s, dict(LAUNCH_CFG))
        assert launched == 0, "перехват человеком держит тихое окно — запуск ждёт"
    finally:
        await _cancel_active(daemon)
        await _reset(eng)


async def test_interrupted_without_reason_code_keeps_previous_pause(_test_db):
    """«Прерван» без кода причины — прежняя максимальная пауза; soft_turns —
    плановая смена сессии, первый шаг лестницы (AH-381/383, 23.12.2026);
    4-элементный кортеж (обратная совместимость чтения) читается как прежде."""
    eng = create_async_engine(URL)
    try:
        await _reset(eng)
        aid, code, tid = await _mk_task(eng, status_key="in_progress")
        await _mk_run(eng, tid, aid, status_key="in_progress", finished=True, outcome="interrupted")
        pauses = [1, 5, 15]
        now = dt.datetime.now(dt.timezone.utc)
        # 4-элементный кортеж — старые читатели не падают, пауза прежняя
        row4 = (now, 1, "interrupted", "in_progress")
        nxt = _retry_at_from_run(row4, "in_progress", dict(LAUNCH_CFG))
        assert nxt is not None and nxt > now + dt.timedelta(minutes=pauses[-1] - 1)
        # soft_turns — плановая ротация: первый шаг лестницы, не максимум
        row5 = (now, 1, "interrupted", "in_progress", "soft_turns")
        nxt5 = _retry_at_from_run(row5, "in_progress", dict(LAUNCH_CFG))
        assert nxt5 is not None and nxt5 > now + dt.timedelta(minutes=pauses[0] - 1)
        assert nxt5 < now + dt.timedelta(minutes=pauses[1])
        # БД: задача с «прерван» без кода не стартует раньше паузы
        daemon = Daemon(_maker(eng), runner=None)
        async with _maker(eng)() as s:
            launched = await daemon._launch_ready(s, dict(LAUNCH_CFG))
        assert launched == 0
    finally:
        await _reset(eng)
