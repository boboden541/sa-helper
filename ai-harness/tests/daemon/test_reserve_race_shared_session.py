"""AH-303: проигрыш гонки резерва не должен калечить ОБЩУЮ сессию тика.

Дефект (QA AH-286, свип №10): reserve_task при проигрыше гонки делал
await session.rollback() на ОБЩЕЙ сессии тика (daemon/runner/reservation.py) —
rollback инвалидирует identity map целиком, и следующий СИНХРОННЫЙ доступ к
атрибуту объекта, загруженного до резерва (стоп-шаг грузит TaskRun/Task/Project,
цикл запуска читает кандидатов — launch.py), запускал refresh-IO вне greenlet:
sqlalchemy.exc.MissingGreenlet, падал весь тик.

Регресс построен как прод: ОДНА sessionmaker-сессия на «тик» (свежая сессия на
попытку, как в test_double_take.py, дефект не воспроизводит — там объекты не
доживают до чтения). Объекты загружены в сессию ДО reserve_task и остаются
читаемыми после проигрыша гонки в обеих ветках (exclusive rowcount=0 и
parallel IntegrityError) — без MissingGreenlet.
"""

from __future__ import annotations

import asyncio

import sqlalchemy as sa
from repository.models import Assignment, Task, TaskType, User
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.runner.reservation import reserve_task
from daemon.scheduler.scheduler import Daemon


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def _seed_contested_task(_test_db):
    """Одна задача in_progress + два агента; возвращает (task_id, agent_id_a, agent_id_b)."""
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
                "assignment RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        type_id = (
            await s.execute(sa.select(TaskType.id).where(TaskType.key == "common_task"))
        ).scalar_one()
        a = (await s.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
        b = (await s.execute(sa.select(User).where(User.name == "Тестировщик"))).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, "
                "description_md, status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-9902', :t, 'Гонка', '', "
                "'in_progress', fv.id, 'medium', u.id "
                'FROM project p, task_type tt, flow_version fv, "user" u '
                "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                "AND fv.task_type_id = tt.id AND fv.is_current AND u.name='Алексей'"
            ),
            {"t": str(type_id)},
        )
        # сброс резерва прошлых прогонов — гонка разыгрывается заново (идемпотентность)
        await s.execute(sa.text("UPDATE task SET reserved_by=NULL, reserved_at=NULL"))
        await s.execute(sa.text("DELETE FROM task_run"))
        await s.commit()
        task_id = (await s.execute(sa.select(Task.id).where(Task.code == "AH-9902"))).scalar_one()
        return str(task_id), str(a.id), str(b.id)


async def test_reserve_race_keeps_shared_session_usable_exclusive(_test_db):
    """Exclusive: после проигрыша гонки (rowcount=0) объекты сессии тика,
    загруженные до reserve_task, остаются читаемыми — без MissingGreenlet."""
    task_id, winner_id, loser_id = await _seed_contested_task(_test_db)
    maker = _maker(_test_db)

    # соседняя «копия демона» забирает резерв (коммит)
    async with maker() as s_other:
        assert await reserve_task(s_other, task_id, winner_id, "in_progress")

    # «тик»: одна сессия, объекты загружены ДО резерва (как стоп-шаг и launch)
    async with maker() as s_tick:
        loaded = (
            (
                await s_tick.execute(
                    sa.select(Task).where(Task.status_key == "in_progress").order_by(Task.code)
                )
            )
            .scalars()
            .all()
        )
        assert len(loaded) == 1
        loser_view = loaded[0]

        won = await reserve_task(s_tick, task_id, loser_id, "in_progress")
        assert won is None, "гонка проиграна: резерв уже занят соседней копией"

        # тик продолжается: чтение атрибутов объектов, загруженных до резерва
        # (launch.py:373–384 читает id/status_key/retry_count/code кандидатов)
        assert loser_view.id is not None
        assert loser_view.status_key == "in_progress"
        assert loser_view.retry_count == 0
        assert loser_view.code == "AH-9902"

        # сессия пригодна для дальнейшей работы тика
        alive = (await s_tick.execute(sa.select(sa.func.count()).select_from(Task))).scalar_one()
        assert alive == 1


async def test_reserve_race_keeps_shared_session_usable_parallel(_test_db):
    """Parallel: двойное взятие тем же агентом (IntegrityError от uq_task_run_active)
    не калечит сессию тика — объекты читаемы, следующий резерв успешен."""
    task_id, agent_a, agent_b = await _seed_contested_task(_test_db)
    maker = _maker(_test_db)

    # первый прогон агента A уже живёт (коммит)
    async with maker() as s_first:
        assert await reserve_task(s_first, task_id, agent_a, "in_progress", mode="parallel")

    # «тик»: одна сессия; агент A пытается взять второй прогон — IntegrityError
    async with maker() as s_tick:
        loser_view = (await s_tick.execute(sa.select(Task).where(Task.id == task_id))).scalar_one()
        assert loser_view is not None

        again = await reserve_task(s_tick, task_id, agent_a, "in_progress", mode="parallel")
        assert again is None, "тот же агент не может взять второй прогон"

        # объект, загруженный до неудачного резерва, читаем
        assert loser_view.id is not None
        assert loser_view.status_key == "in_progress"
        assert loser_view.code == "AH-9902"

        # сессия пригодна: соседний агент резервирует независимо (как в матрице)
        other = await reserve_task(s_tick, task_id, agent_b, "in_progress", mode="parallel")
        assert other, "второй агент резервирует в той же сессии после чужого IntegrityError"
        assert loser_view.retry_count == 0


async def _seed_ready_tasks(_test_db, n: int) -> str:
    """n готовых задач + назначение replacement живому не-сервисному агенту
    («Разработчик»): матрица launch-цикла берёт только is_service=False."""
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
                "assignment RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        type_id = (
            await s.execute(sa.select(TaskType.id).where(TaskType.key == "common_task"))
        ).scalar_one()
        agent = (await s.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
        await s.execute(
            sa.insert(Assignment).values(
                task_type_id=type_id, status_key="in_progress", user_id=agent.id
            )
        )
        # стационарное состояние живого демона: служебные ключи app_setting
        # уже существуют. Иначе два ОДНОВРЕМЕННЫХ тика на пустой таблице
        # вставляют одни и те же ключи в один момент — конкурентная вставка
        # даёт pk_app_setting UniqueViolation (гонка тестовой среды, не
        # дефект резервации; в проде ключи созданы первым тиком давно).
        # retention_last = сегодня: шаг retention выходит сразу, как в проде.
        await s.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES "
                "('daemon:heartbeat', ''), ('daemon:settings_audit', '{}'), "
                "('runlog.retention_last', to_char(now() at time zone 'utc', 'YYYY-MM-DD')) "
                "ON CONFLICT (key) DO NOTHING"
            )
        )
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, "
                "description_md, status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-' || (2000 + g), :t, 'Готов ' || g, '', "
                "'in_progress', fv.id, 'medium', u.id "
                'FROM project p, task_type tt, flow_version fv, "user" u, '
                "generate_series(1, :n) g "
                "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                "AND fv.task_type_id = tt.id AND fv.is_current AND u.name='Алексей'"
            ),
            {"t": str(type_id), "n": n},
        )
        await s.commit()
        return str(agent.id)


async def test_concurrent_ticks_loser_survives_without_missing_greenlet(_test_db):
    """Сценарий QA AH-286 (свип №10 + гонка двух тиков): два демона тикают
    одновременно по общему пулу готовых задач; тик, проигравший гонку
    резерва, завершается ШТАТНО — раньше rollback в reserve_task валил его
    с MissingGreenlet, и всё после стоп-шага терялось."""
    await _seed_ready_tasks(_test_db, 8)
    maker = _maker(_test_db)
    daemons = [Daemon(maker, runner=None), Daemon(maker, runner=None)]

    # полный tick(): свип + стоп-шаг + launch — обе копии одновременно
    summaries = await asyncio.gather(*(d.tick() for d in daemons))

    launched = sum(s["launched"] for s in summaries)
    assert launched == 8, f"каждая задача взята ровно один раз, взято {launched}"
    assert all(s["stop_requested"] == 0 for s in summaries)  # стоп-шаг исполнился

    # гасим фоновые _go (runner=None → ошибочный путь держит сессии),
    # иначе teardown не дропнет БД — по образцу test_parallel_matrix.py
    for d in daemons:
        for t in list(d._active.values()):
            t.cancel()
        await asyncio.gather(*d._active.values(), return_exceptions=True)
