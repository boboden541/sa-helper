"""Тики автоматики: зеркала историй, автовозврат из blocked, свипы.

Вынесено из scheduler.py (рефакторинг 04.11.2026 — лимит 800 строк);
поведение не менялось. Миксин TicksMixin подключается в Daemon (core).
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import time
import uuid

import sqlalchemy as sa
from domain.mirroring.predicates import CHILD_BLOCKED
from repository.models import Task, TaskRelation, TaskType
from sqlalchemy.ext.asyncio import AsyncSession

from daemon.runner.reservation import release_reservation
from daemon.scheduler.helpers import _chronicle, log

# AH-305 (инцидент 11.12.2026): алерт «слоты запусков зависли» — порог подряд
# идущих тиков с занятым лимитом параллелизма при отсутствии живых прогонов
# в БД и окно троттлинга повтора (по образцу flap-watch: только сигнал)
_STUCK_SLOTS_TICKS = 3
_STUCK_SLOTS_NOTIFY_WINDOW = 300.0

# Аудит настроек демона (FNR_18 4.1.1-доп, инцидент 12.12.2026: max_parallel=0
# через exec-SQL мимо API): критические ключи сравниваются со снапшотом каждый
# тик; внешняя мутация (SQL руками агента, правка в БД, любая дорога) попадает
# в журнал настроек в течение одного тика — кто/когда/было→стало.
SETTINGS_AUDIT_KEY = "daemon:settings_audit"
SETTINGS_AUDIT_KEYS = (
    "daemon.max_parallel",
    "daemon.tick_seconds",
    "daemon.max_attempts",
    "daemon.retry_pauses_minutes",
    "daemon.soft_turns",
    "daemon.max_turns",
    "daemon.timeout_start_seconds",
    "daemon.timeout_work_seconds",
    "daemon.acceptance_budget_minutes",
    "daemon.warn_runs_per_task",
    "daemon.max_runs_per_task",
    "daemon.stall_runs",
    "daemon.check_timeout_seconds",
    "daemon.question_wait_minutes",
    "daemon.command_policy",
    "daemon.command_refuse",
    "daemon.command_ask",
    "daemon.command_trusted_hosts",
    "daemon.protected_ports",
    "daemon.protected_dbs",
    "daemon.stop_grace_seconds",
    "daemon.check_fail_limit",
    "daemon.self_check_budget_seconds",
    "daemon.idle_timeout_limit",
    "daemon.notes_streak_directive",
    "daemon.notes_streak_block",
)


class TicksMixin:
    async def _tick_qa_cleanup(self, session: AsyncSession) -> dict:
        """Уборка ресурсов проб (FNR_18 4.2.3): прогоны, закрытые в окне,
        с открытыми записями реестра — гасятся при любом исходе закрытия
        (успех/отказ/обрыв/свип). По-ресурсная изоляция отказов; живой контур
        и demo_data не убираются (пропуск с вопросом владельцу)."""
        from usecase.qa.cleanup import reap_recently_closed

        return await reap_recently_closed(session, session.get_bind, window_seconds=300)

    async def _tick_qa_orphan_sweep(self, session: AsyncSession) -> dict:
        """Ночной дозор (FNR_18 4.2.4): раз в сутки — осиротевшие записи реестра
        и Exited-контейнеры проектов задач. Сбой шага не роняет тик."""
        from usecase.qa.cleanup import nightly_orphan_sweep

        return await nightly_orphan_sweep(session)

    async def _tick_stack_ops(self, session: AsyncSession, cfg: dict[str, str]) -> int:
        """Стековые операции (FNR_18 4.2.5): окно рестарта — исполнение при
        пустом конвейере, TTL отложенных, реконсиляция executing (рестарт убил
        процесс демона; оживший демон подтверждает операцию как done). Одна
        операция за тик. Рестарт — отчуждённый процесс: переживает смерть демона."""
        import asyncio as aio
        import datetime as dt

        from infrastructure.paths import host_to_container
        from repository.models import Project, QaStackOp, Task, TaskRun

        if (cfg.get("daemon.stack_op_enabled") or "true") == "false":
            return 0
        try:
            ttl = int(cfg.get("daemon.stack_op_ttl_minutes") or 30)
        except ValueError:
            ttl = 30
        now = dt.datetime.now(dt.timezone.utc)
        ops = (
            await session.execute(
                sa.select(QaStackOp)
                .where(QaStackOp.status.in_(("requested", "deferred", "executing")))
                .order_by(QaStackOp.created_at)
            )
        ).scalars()
        active = (
            await session.execute(
                sa.select(sa.func.count()).select_from(TaskRun).where(TaskRun.finished_at.is_(None))
            )
        ).scalar_one()
        handled = 0
        for op in ops:
            if op.status == "executing":
                # реконсиляция: executing старше 3 минут + этот демон жив =
                # рестарт состоялся (иначе бы тик не шёл)
                if op.updated_at and now - op.updated_at > dt.timedelta(minutes=3):
                    op.status = "done"
                    op.executed_at = now
                    await self._stack_op_chronicle(
                        session, op.task_id, "Рестарт демона выполнен (окно рестарта)"
                    )
                    await session.commit()
                    handled += 1
                continue
            if now - op.created_at > dt.timedelta(minutes=ttl):
                op.status = "expired"
                await self._stack_op_chronicle(
                    session,
                    op.task_id,
                    f"Стековая операция истекла (TTL {ttl} мин) — вопрос владельцу",
                )
                await session.commit()
                continue
            if active > 0:
                if op.status == "requested":
                    op.status = "deferred"
                    await self._stack_op_chronicle(
                        session,
                        op.task_id,
                        f"Стековая операция отложена: конвейер непуст ({active} активных)",
                    )
                    await session.commit()
                continue
            # окно: конвейер пуст — исполняем; отчуждённый дочерний процесс
            # переживает смерть демона (рестарт гасит контейнер прямо сейчас)
            task_row = await session.get(Task, op.task_id)
            project = await session.get(Project, task_row.project_id) if task_row else None
            repo_container = host_to_container(project.path) if project and project.path else None
            if not repo_container:
                op.status = "failed"
                await self._stack_op_chronicle(
                    session,
                    op.task_id,
                    "Стековая операция не удалась: путь проекта трекера не найден",
                )
                await session.commit()
                continue
            op.status = "executing"
            op.updated_at = now
            await session.commit()
            compose_dir = f"{str(repo_container).rstrip('/')}/ai-harness"
            script = f"sleep 2 && cd '{compose_dir}' && docker compose up -d daemon"
            aio.create_subprocess_exec(
                "/bin/sh",
                "-c",
                script,
                stdout=aio.subprocess.DEVNULL,
                stderr=aio.subprocess.DEVNULL,
                start_new_session=True,
            )
            await self._stack_op_chronicle(
                session, op.task_id, "Окно рестарта: конвейер пуст — исполняется рестарт демона"
            )
            handled += 1
            return handled  # одна операция за тик
        return handled

    @staticmethod
    async def _stack_op_chronicle(session: AsyncSession, task_id, text: str) -> None:
        from daemon.scheduler.helpers import _chronicle

        session.add(_chronicle(task_id, "auto", text))
        await session.commit()

    async def _tick_settings_audit(self, session: AsyncSession) -> int:
        """Детектор внешних мутаций критических настроек демона. Ключи,
        журналируемые собственными usecase-ами (daemon.paused, runlog.retention_days,
        agents.tools_dir), в набор не входят — чтобы не дублировать журнал.
        Первый прогон только фиксирует снапшот. Возвращает число расхождений."""
        import json

        from repository.models import AppSetting, User
        from usecase.journal.settings_journal import record_and_commit

        rows = (
            await session.execute(
                sa.select(AppSetting.key, AppSetting.value).where(
                    AppSetting.key.in_(SETTINGS_AUDIT_KEYS)
                )
            )
        ).all()
        current = dict(rows)
        snap = await session.get(AppSetting, SETTINGS_AUDIT_KEY)
        prev: dict | None = None
        if snap is not None:
            try:
                prev = json.loads(snap.value)
            except (TypeError, ValueError):
                prev = None
        if prev is None:
            await self._upsert_setting(session, SETTINGS_AUDIT_KEY, json.dumps(current))
            await session.commit()
            return 0
        diffs: list[dict] = [
            {"field": key, "old": prev.get(key, "(нет)"), "new": value}
            for key, value in current.items()
            if prev.get(key) != value
        ]
        diffs += [
            {"field": key, "old": prev[key], "new": "(ключ удалён)"}
            for key in prev
            if key not in current
        ]
        if diffs:
            who = (
                await session.execute(
                    sa.select(User.id)
                    .where(User.is_chat_bot.is_(False))
                    .order_by(User.created_at)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if who:
                await record_and_commit(
                    session,
                    who,
                    "settings",
                    "Внешнее изменение настроек демона (аудит тика; путь — вне настроек-ресурсов)",
                    diffs,
                )
        await self._upsert_setting(session, SETTINGS_AUDIT_KEY, json.dumps(current))
        await session.commit()
        return len(diffs)

    @staticmethod
    async def _upsert_setting(session: AsyncSession, key: str, value: str) -> None:
        await session.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES (:k, :v) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"k": key, "v": value},
        )

    async def _tick_mirroring(self, session: AsyncSession, standing: dict | None = None) -> int:
        """Пересчёт зеркалирования всех живых историй (постановка: каждый тик).

        Заморозка (СТ FNR_17 §4.2.2.2.5-6): статус истории «стоящего» проекта
        (пауза ∪ архив) в тике не пересчитывается — решает проект САМОЙ
        истории, даже если статусы её задач в других проектах изменились;
        история активного проекта пересчитывается по своим задачам как раньше,
        даже если часть их стоит. Ручные пересчёты (привязка к истории, отчёт
        агента) не через этот метод — не заморожены (СТ п.9)."""
        from repository.project_queries import project_conveyor_states
        from usecase.story.mirror import recompute_story_mirroring

        if standing is None:
            standing = await project_conveyor_states(session)
        stories = (
            (
                await session.execute(
                    sa.select(Task)
                    .join(TaskType, TaskType.id == Task.task_type_id)
                    .where(TaskType.key == "story", Task.status_key.notin_(("done", "canceled")))
                )
            )
            .scalars()
            .all()
        )
        changed = 0
        for story in stories:
            st = standing.get(story.project_id)
            if st is not None and (st.state.paused or st.state.archived):
                continue
            if await recompute_story_mirroring(session, story):
                changed += 1
        return changed

    async def _tick_flap_watch(self, session: AsyncSession, cfg: dict[str, str]) -> None:
        """Предохранитель циклов автозеркала (только сигнал): автопереходов
        истории больше порога за 10 минут — уведомление «mirror_flapping».
        Сам цикл останавливают защёлки движка; это контроль «а вдруг защита
        где-то обойдена» — аномалия не должна молчать в хронике (урок
        ночных 171 автопереводов без единого алерта)."""
        from usecase.journal.notifications import raise_event

        try:
            threshold = int(cfg.get("daemon.flap_window_transitions") or 6)
        except ValueError:
            threshold = 6
        rows = (
            await session.execute(
                sa.text(
                    "SELECT t.code, count(*) AS n FROM chronicle c "
                    "JOIN task t ON t.id = c.task_id "
                    "JOIN task_type tt ON tt.id = t.task_type_id "
                    "WHERE c.event_type = 'transition' AND c.author_kind = 'auto' "
                    "AND c.rule_code <> 'AUTO_LATCH' "
                    "AND c.created_at > now() - interval '10 minutes' "
                    "AND tt.key = 'story' "
                    "GROUP BY t.code HAVING count(*) >= :n"
                ),
                {"n": threshold},
            )
        ).mappings()
        for row in rows:
            await raise_event(
                session,
                row["code"],
                "mirror_flapping",
                f"История {row['code']}: {row['n']} автопереходов за 10 минут "
                "(порог " + str(threshold) + ") — подозрение на цикл автозеркала",
            )
        await session.commit()

    def _path_check_pool(self, projects: int) -> concurrent.futures.ThreadPoolExecutor:
        """Выделенный пул потоков шага проверки пути (ревью AH-282, B1).

        task.cancel() не прерывает УЖЕ ЗАПУЩЕННЫЙ поток, а default executor
        у единственного цикла демона один и общий: мост sync_bridge (bridge.py,
        to_thread) ждёт его await-ом без таймаута — зависшие проверки сетевых
        каталогов (stale NFS/SMB-маунт) в общем пуле насыщают воркеров и
        останавливают весь тик, heartbeat протухает при живом процессе
        (restart: unless-stopped выход процесса не ловит). Воркеры шага
        запирают деградацию внутри шага (все проекты уходят в unknown —
        штатное поведение по СТ §4.2.1.2.4), мост и остальные шаги продолжают
        работать на default executor. Размер — с запасом по числу проектов,
        потолок 32.
        """
        pool = getattr(self, "_path_check_executor", None)
        if pool is None:
            pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=min(max(4, projects), 32),
                thread_name_prefix="path-check",
            )
            self._path_check_executor = pool
        return pool

    async def _tick_project_paths(self, session: AsyncSession, cfg: dict[str, str]) -> dict:
        """Проверка пути всех не-архивных проектов (СТ FNR_17 §4.2.1.2).

        Каждый тик, в том числе на глобальной паузе (AC-4.2.1.7); архивные
        не проверяются (AC-4.2.1.6). Проверки каталогов — вне основного потока
        тика (выделенный пул _path_check_pool — ревью B1) под ОБЩИМ лимитом
        5 с на все проекты
        (НФТ §4.2.1.5.1): по таймауту проекты без результата получают unknown,
        позднее завершившаяся проверка результат не перезаписывает — задача
        отменена до записи (п. 5). Запись результатов — одним executemany-
        запросом: проект, удалённый между чтением и записью, даёт 0 строк,
        не ошибку (AC-4.2.1.8); ORM-экземпляры не используются — stale-объект
        удалённого проекта уронил бы flush. Уведомления — по переходам
        (ok|unknown → missing|readonly поднимает, missing|readonly|unknown
        → ok снимает — в том числе правка пути на существующий каталог,
        AH-306; переход В unknown уведомление не трогает — п. 6-7).
        Установившийся режим: чтение + запись = 2 обращения к БД (НФТ §4.2.1.5.3).
        """
        import asyncio

        from repository.models import Project
        from usecase.journal.notifications import raise_event, resolve

        from daemon import path_check

        rows = (
            (
                await session.execute(
                    sa.select(
                        Project.id, Project.mnemonic, Project.path, Project.path_status
                    ).where(Project.is_archived.is_(False))
                )
            )
            .mappings()
            .all()
        )
        if not rows:
            return {}

        results: dict = {}
        loop = asyncio.get_running_loop()
        pool = self._path_check_pool(len(rows))

        async def _check_one(project_id, host_path: str) -> None:
            try:
                results[project_id] = await loop.run_in_executor(
                    pool, path_check.check_directory, host_path
                )
            except Exception as err:  # noqa: BLE001 — неожиданный отказ → unknown, тик живёт
                results[project_id] = ("unknown", str(err))

        tasks = [asyncio.create_task(_check_one(row["id"], row["path"])) for row in rows]
        _, pending = await asyncio.wait(tasks, timeout=path_check.CHECK_TIMEOUT_SECONDS)
        for task in pending:
            task.cancel()  # поздний результат отбрасывается (СТ §4.2.1.2.5)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        checked_at = dt.datetime.now(dt.timezone.utc)
        params: list[dict] = []
        for row in rows:
            status, detail = results.get(row["id"], ("unknown", path_check.UNKNOWN_TIMEOUT_DETAIL))
            params.append(
                {"pid": row["id"], "status": status, "checked_at": checked_at, "detail": detail}
            )
            if row["path_status"] in ("ok", "unknown") and status in ("missing", "readonly"):
                await raise_event(
                    session,
                    row["mnemonic"],
                    "provider_or_path_down",
                    f"Путь проекта {row['mnemonic']} недоступен: {detail}",
                    tech_detail=detail,
                )
            elif row["path_status"] in ("missing", "readonly", "unknown") and status == "ok":
                # unknown → ok тоже восстановление (AH-306): путь только что
                # проверен и доступен — правка пути на существующий каталог
                # сбрасывает path_status в unknown (projects.py), прежнее
                # уведомление по мнемонике устарело
                await resolve(session, row["mnemonic"], ["provider_or_path_down"])

        # запись через Core-таблицу (не ORM-entity): executemany одним запросом,
        # удалённый проект даёт 0 строк без ошибки; ORM-bulk update по списку
        # параметров потребовал бы первичный ключ в каждом словаре
        project_table = Project.__table__
        await session.execute(
            sa.update(project_table)
            .where(project_table.c.id == sa.bindparam("pid"))
            .values(
                path_status=sa.bindparam("status"),
                path_checked_at=sa.bindparam("checked_at"),
                path_detail=sa.bindparam("detail"),
            ),
            params,
        )
        await session.commit()

        counts = {"ok": 0, "missing": 0, "readonly": 0, "unknown": 0}
        for param in params:
            counts[param["status"]] += 1
        return {"checked": len(params), "timed_out": bool(pending), **counts}

    async def _tick_unblock(self, session: AsyncSession, standing: dict | None = None) -> int:
        """Правило AUTO_UNBLOCK: задача в blocked из-за жёстких связей возвращается
        в работу автоматически, когда последний блокер закрыт (решение владельца
        29.10.2026 — «перевод должен работать по правилам flow», подпись ребра
        «Автоматом или ручное вмешательство»). Природа блокера определяется
        наличием связей blocked_by; задачи без связей (провалы агентов, конфликт
        слияния) остаются человеку — по СТ. Истории не трогаем: их ведут зеркала
        M1/M5. Один переход за вызов, событие с rule_code в хронику.

        Заморозка (СТ FNR_17 §4.2.2.2.7): задачи «стоящих» проектов (пауза ∪
        архив) не возвращаются в работу, даже если блокираторы закрылись."""
        from domain.transition.engine import STAGE_ORDER, Subject, check_edge
        from domain.transition.graph import load_graph
        from repository.models import FlowTransition, FlowVersion
        from repository.project_queries import project_conveyor_states
        from usecase.task.gates import load_gate_data
        from usecase.task.transition import TransitionDenied, apply_transition, task_flow_version_id

        if standing is None:
            standing = await project_conveyor_states(session)

        rows = (
            await session.execute(
                sa.select(Task, TaskType.key.label("type_key"))
                .join(TaskType, TaskType.id == Task.task_type_id)
                .where(
                    Task.status_key.in_(CHILD_BLOCKED),
                    TaskType.key != "story",
                    Task.reserved_by.is_(None),
                )
            )
        ).all()
        returned = 0
        for task, _type_key in rows:
            # заморозка правила (СТ FNR_17 §4.2.2.2.7): «стоящий» проект —
            # пауза ∪ архив; задача без проекта (NULL) — как раньше
            st = standing.get(task.project_id)
            if st is not None and (st.state.paused or st.state.archived):
                continue
            from daemon.scheduler.migration_limit import auto_unblock_allowed

            if not auto_unblock_allowed(task.blocked_rule):
                continue  # блок лимита, дозора или агента снимает человек, а не связи
            # природа блокера — наличие связей blocked_by ЛЮБЫХ (решение
            # 29.10.2026: «есть связи blocked_by и все блокеры закрыты»);
            # фильтр открытых — только в still_open ниже. До 12.12.2026 здесь
            # стоял фильтр открытых, и правило не срабатывало никогда: пустой
            # список закрытых блокеров уходил в «не зависимости» раньше
            # проверки still_open (найдено тестом AC-4.2.2.3 AH-283).
            blockers = (
                (
                    await session.execute(
                        sa.select(Task.code)
                        .join(TaskRelation, TaskRelation.to_task == Task.id)
                        .where(
                            TaskRelation.from_task == task.id,
                            TaskRelation.kind == "blocked_by",
                        )
                    )
                )
                .scalars()
                .all()
            )
            if not blockers:
                continue  # природа блокера не зависимости — человеку (СТ)
            # FNR-22 4.2.3: дети одной истории ждут вливания предшественника,
            # отменённый предшественник не разблокирует
            from usecase.task.blockers import open_blocker_count

            still_open = await open_blocker_count(session, task)
            if still_open:
                continue
            graph = await load_graph(session, await task_flow_version_id(session, task))
            subject = Subject(kind="auto")
            gates = await load_gate_data(session, task)
            edges = (
                (
                    await session.execute(
                        sa.select(FlowTransition.to_status)
                        .join(FlowVersion, FlowVersion.id == FlowTransition.flow_version_id)
                        .where(
                            FlowVersion.task_type_id == task.task_type_id,
                            FlowVersion.is_current.is_(True),
                            FlowVersion.is_published.is_(True),
                            FlowTransition.from_status == "blocked",
                        )
                    )
                )
                .scalars()
                .all()
            )
            # детерминированный выбор: ближайший рабочий статус по порядку стадий
            for target in sorted(set(edges), key=lambda s: STAGE_ORDER.get(s, 99)):
                decision = check_edge(graph, "blocked", target, subject, gates)
                if decision.allowed:
                    try:
                        await apply_transition(
                            session,
                            None,
                            task.code,
                            target,
                            subject_kind="auto",
                            rule_code="AUTO_UNBLOCK",
                            _allow_cascade=False,
                        )
                        session.add(
                            _chronicle(
                                task.id,
                                "auto",
                                f"Блокеры сняты ({', '.join(sorted(set(blockers)))}) — "
                                f"автовозврат из «Заблокировано» в «{target}»",
                            )
                        )
                        await session.commit()
                        returned += 1
                    except TransitionDenied:
                        continue
                    break
        return returned

    async def _touch_active(self, session: AsyncSession) -> None:
        """Прогоны этого демона живы: обновляем heartbeat (смерть процесса ловит sweep)."""
        if not self._active:
            return
        now = dt.datetime.now(dt.timezone.utc)
        # AH-305: пульсируют только ЖИВЫЕ слоты — записи с завершившейся
        # asyncio-таской (зависшие при отмене/остановке прогона) консервировать
        # пульсом нельзя: с живым пульсом heartbeat-свип их не забирает никогда
        run_ids = [rid for rid, t in self._active.items() if not t.done()]
        await session.execute(
            sa.text(
                "UPDATE task_run SET heartbeat_at = :n WHERE finished_at IS NULL "
                "AND id = ANY(:rids)"
            ),
            {"n": now, "rids": run_ids},
        )
        live_keys = set(run_ids)
        codes = sorted({m["task_code"] for rid, m in self._runs.items() if rid in live_keys})
        await session.execute(
            sa.text(
                "UPDATE task SET heartbeat_at = :n WHERE reserved_by IS NOT NULL "
                "AND code = ANY(:codes)"
            ),
            {"n": now, "codes": codes},
        )
        await session.commit()

    async def _sweep_stale_slots(self, session: AsyncSession) -> int:
        """Свип-страховка зависших слотов запусков (AH-305, инцидент 11.12.2026).

        Записи _active/_runs, чья asyncio-таска уже done() или чей task_run в
        БД закрыт (finished_at) либо не существует, вычищаются автоматически:
        иначе молчаливый break по len(_active) >= daemon.max_parallel в
        _launch_ready глушит очередь без единой записи в логе. Страховка, а не
        основной механизм: основной гарант — внешний finally посадки (_go в
        launch.py). Возвращает число вычищенных слотов."""
        if not self._active:
            return 0
        reaped: list[str] = []
        # 1) таска завершилась — слот мёртв независимо от БД (консервация
        #    done-записей в _force_stops и утечка подготовки _run_task больше
        #    не держат зомби, но будущая регрессия не должна молчать)
        for rid, t in list(self._active.items()):
            if t.done():
                reaped.append(rid)
        # 2) прогон в БД закрыт или строки нет — слот не отражает живой прогон
        #    (один запрос по ключам, образец — _check_interrupts)
        rest = [rid for rid in self._active if rid not in reaped]
        checked: list[uuid.UUID] = []
        for rid in rest:
            try:
                checked.append(uuid.UUID(str(rid)))
            except (ValueError, AttributeError, TypeError):
                reaped.append(rid)  # мусорный ключ учёта живым прогоном быть не может
        if checked:
            rows = (
                (
                    await session.execute(
                        sa.text(
                            "SELECT id::text FROM task_run "
                            "WHERE id = ANY(:rids) AND finished_at IS NULL"
                        ),
                        {"rids": checked},
                    )
                )
                .scalars()
                .all()
            )
            live = set(rows)
            reaped.extend(str(rid) for rid in rest if str(rid) not in live)
        for rid in reaped:
            self._active.pop(rid, None)
            self._runs.pop(rid, None)
        if reaped:
            log.warning(
                "свип слотов: вычищено %d зависших записей _active/_runs (%s)",
                len(reaped),
                ", ".join(str(rid)[:8] for rid in reaped),
            )
        return len(reaped)

    async def _tick_stuck_slots(self, session: AsyncSession, cfg: dict[str, str]) -> bool:
        """Наблюдаемость молчаливого стопа очереди запусков (AH-305, инцидент
        11.12.2026): лимит параллелизма занят N тиков подряд при отсутствии
        живых task_run в БД — уведомление «слоты запусков зависли», чтобы
        остановка очереди больше не была невидимой. Занятый лимит при ЖИВЫХ
        прогонах — штатная работа и не алертит (проверка живости в БД
        обязательна). Только сигнал, повтор не чаще окна троттлинга (по образцу
        flap-watch). True — уведомление поднято."""
        from usecase.journal.notifications import raise_event

        max_parallel = int(cfg.get("daemon.max_parallel", "4"))
        stuck = False
        if len(self._active) >= max_parallel:
            rids = []
            for rid in self._active:
                try:
                    rids.append(uuid.UUID(str(rid)))
                except (ValueError, AttributeError, TypeError):
                    continue  # мусорный ключ учёта — живым прогоном быть не может
            live = (
                await session.execute(
                    sa.text(
                        "SELECT count(*) FROM task_run "
                        "WHERE id = ANY(:rids) AND finished_at IS NULL"
                    ),
                    {"rids": rids},
                )
            ).scalar_one()
            stuck = live == 0
        counter = getattr(self, "_stuck_slots_ticks", 0)
        counter = counter + 1 if stuck else 0
        self._stuck_slots_ticks = counter
        if counter < _STUCK_SLOTS_TICKS:
            return False
        now = time.monotonic()
        # сантинел None: 0.0 на свежем раннере/хосте мал (uptime < окна) и
        # глушал ПЕРВЫЙ алерт — CI падал [False, False, False]
        last = getattr(self, "_stuck_slots_at", None)
        if last is not None and now - last < _STUCK_SLOTS_NOTIFY_WINDOW:
            return False
        self._stuck_slots_at = now
        await raise_event(
            session,
            "DAEMON",
            "stuck_slots",
            f"Демон: слоты запусков зависли — занято {len(self._active)} из "
            f"max_parallel={max_parallel}, живых прогонов в БД нет ({counter} тиков "
            "подряд). Очередь запусков не движется — требуется разбор",
        )
        await session.commit()
        log.warning(
            "слоты запусков зависли: %d записей _active при max_parallel=%s без живых "
            "прогонов в БД (%d тиков подряд) — уведомление поднято",
            len(self._active),
            max_parallel,
            counter,
        )
        return True

    async def _sweep_dead_runs(self, session: AsyncSession, cfg: dict[str, str]) -> int:
        """Потеря heartbeat ≥ 3 тиков → резерв снят, попытка неудачна (AC-4.3.1.2)."""
        from repository.models import TaskRun

        # порог = таймауту старта прогона: пульс — детектор смерти ДЕМОНА,
        # а не отзывчивости SDK (медленный тик под нагрузкой node/стриминга
        # не должен убивать живой прогон; отзывчивость агента ловят таймауты
        # старта/работы). 90 с на практике убивали живые прогоны (VITRINA).
        threshold = dt.timedelta(seconds=max(300, int(cfg.get("daemon.tick_seconds", "30")) * 3))
        now = dt.datetime.now(dt.timezone.utc)
        dead = (
            await session.execute(
                sa.select(TaskRun, Task)
                .join(Task, Task.id == TaskRun.task_id)
                .where(TaskRun.finished_at.is_(None), TaskRun.heartbeat_at < now - threshold)
            )
        ).all()
        lost = 0
        for run, task in dead:
            if run.stop_requested_at is not None:
                # СТ FNR_17 §4.3.1.2 п.12 (AH-286): прогон с запросом, потерявший
                # пульс, — процесса не существует (в т.ч. после перезапуска
                # демона): закрыть как остановленный — «прерван»/paused, время
                # остановки = момент закрытия, попытка НЕ списывается, вопросы
                # закрыты — запрос переживает перезапуск, живя в базе
                from daemon.questions import close_open_questions

                await close_open_questions(session, str(run.id))
                await release_reservation(
                    session,
                    task.id,
                    str(run.id),
                    "interrupted",
                    "heartbeat пропал — прогон закрыт очисткой по запросу на остановку",
                    reason_code="paused",
                    commit=False,
                )
                await session.execute(
                    sa.update(TaskRun)
                    .where(TaskRun.id == run.id, TaskRun.stopped_at.is_(None))
                    .values(stopped_at=now)
                )
                session.add(
                    _chronicle(
                        task.id,
                        "heartbeat",
                        "Heartbeat пропал — прогон с запросом на остановку закрыт "
                        "очисткой (попытка не списана)",
                    )
                )
            else:
                # по прогону (parallel: у задачи живёт соседний прогон — не трогаем)
                await release_reservation(
                    session, task.id, str(run.id), "failed", "heartbeat пропал — возврат в очередь"
                )
                task.retry_count += 1
                session.add(
                    _chronicle(
                        task.id,
                        "heartbeat",
                        f"Heartbeat пропал — резерв снят (попытка {run.attempt_no})",
                    )
                )
            lost += 1
        if lost:
            await session.commit()
        return lost

    # --- запуск готовых задач ----------------------------------------------
