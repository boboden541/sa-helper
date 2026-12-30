"""Шаг тика «остановка прогонов» (СТ FNR_17 §4.3.1, AH-286).

Единый механизм, которым обе паузы и удаление проекта останавливают агентов:

- фаза A (разметка): незавершённым не-чат прогонам зон остановки — все при глобальной
  паузе `daemon.paused`, прогоны задач паузного проекта (`project.paused`),
  прогоны с признаком `project_deleting` (пишет сценарий удаления 4.7.3),
  прогоны задач в блокирующем статусе (flow_status.is_blocking; инцидент AH-374:
  форс-блок не гасил активный прогон) —
  ставится запрос на остановку `task_run.stop_requested_at` (миграция 0025) и
  пишется хроника «Работа остановлена человеком: <причина>». Повторные тики
  время и хронику не дублируют.
- фаза B (принудительная остановка): прогоны ЭТОГО демона (чужие не трогаются —
  правило 11 СТ, их закроет очистка по потере пульса) по решению «сейчас ли»:
  раннер без доставки команды (`can_deliver_stop=False`, контракт AH-287),
  признак удаления проекта, нулевой срок или истёкший срок
  `daemon.stop_grace_seconds` → cancel + ожидание выхода ≤ 60 с. Время
  фактической остановки — момент РЕАЛЬНОГО выхода сопрограммы (finally
  `_run_task` / фолбэк здесь); не вышла за 60 с — ошибка в журнал демона,
  stopped_at не ставится, повтор на следующем тике (правило 13). Незакрытый
  отчётом прогон закрывается: исход «прерван», код `paused`, резерв снят,
  открытые вопросы закрыты, попытка НЕ списывается.

Миксин подключается в Daemon (scheduler.py); вызов — в tick() до ветки
глобальной паузы (шаг работает в обеих ветках) и до отбора кандидатов.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import uuid

import sqlalchemy as sa
from repository.models import Project, Task, TaskRun, User
from sqlalchemy.ext.asyncio import AsyncSession

from daemon.config import stop_grace_seconds
from daemon.runner.reservation import release_reservation
from daemon.scheduler.handoff import _fallback_document
from daemon.scheduler.helpers import _chronicle

log = logging.getLogger("daemon")

# СТ §4.3.1.2 п.13: сопрограмма не вышла после отмены — ошибка и повтор на
# следующем тике; 60 с — из канона
_FORCE_WAIT_SECONDS = 60

# стоп-кран окна контекста (watermark) — не человек: честная причина в
# хронике и деталях прогона, код исхода context_migration (лёгкий старт
# следующей сессии, попытка не списывается)
CONTEXT_STOP_REASON = "окно контекста переполнено — плановый перенос работы в новую сессию"


class StopsMixin:
    async def _tick_stops(self, session: AsyncSession, cfg: dict[str, str]) -> tuple[int, int]:
        """Шаг остановки прогонов: (поставлено запросов, остановлено принудительно)."""
        requested = await self._mark_stop_requests(session)
        # транзакция разметки закрывается до ожиданий выхода сопрограмм —
        # idle-in-transaction на время ожидания замораживала тики (29.10.2026)
        await session.commit()
        requested += await self._budget_stops(session, cfg)
        await session.commit()
        await self._sync_stop_cache(session)
        stopped = await self._force_stops(session, cfg)
        return requested, stopped

    async def _budget_stops(self, session: AsyncSession, cfg: dict[str, str]) -> int:
        """Стоп-кран бюджета (FNR-21 FR-6.4): активный прогон, превысивший
        daemon.max_tokens_per_run, или задача с суммой прогонов выше
        daemon.max_tokens_per_task получают stop_requested_at (гасятся штатным
        _force_stops с запасным документом), а задача — blocked с уведомлением:
        «Поднять лимит и продолжить» решает человек. 0 = кран выключен.
        daemon.budget_cache_weight — вес кэш-токенов в сумме (инцидент AH-374:
        кран считал перечитывания кэша 1:1, хотя их тарифная цена кратно
        ниже; дефолт 1.0 — прежняя семантика)."""
        from usecase.journal.notifications import raise_event

        max_run = int(cfg.get("daemon.max_tokens_per_run") or 0)
        max_task = int(cfg.get("daemon.max_tokens_per_task") or 0)
        if not max_run and not max_task:
            return 0
        try:
            cache_w = float(cfg.get("daemon.budget_cache_weight") or "1.0")
        except ValueError:
            cache_w = 1.0
        cache_w = min(max(cache_w, 0.0), 10.0)
        rids = []
        for rid in self._active:
            try:
                rids.append(uuid.UUID(str(rid)))
            except (ValueError, AttributeError, TypeError):
                continue
        if not rids:
            return 0
        cache_sum = "CAST(round(t2.cache_tokens * CAST(:w AS numeric)) AS bigint)"
        rows = (
            await session.execute(
                sa.text(
                    "SELECT tr.id::text, t.id, t.code, "
                    "tr.input_tokens + tr.output_tokens "
                    f"+ CAST(round(tr.cache_tokens * CAST(:w AS numeric)) AS bigint) AS run_tok, "  # noqa: E501
                    f"coalesce((SELECT sum(t2.input_tokens + t2.output_tokens + {cache_sum}) "
                    "FROM task_run t2 WHERE t2.task_id = tr.task_id), 0) AS task_tok "
                    "FROM task_run tr JOIN task t ON t.id = tr.task_id "
                    "WHERE tr.id = ANY(:rids) AND tr.finished_at IS NULL "
                    "AND tr.stop_requested_at IS NULL AND t.status_key <> 'blocked'"
                ),
                {"rids": rids, "w": cache_w},
            )
        ).all()
        marked = 0
        blocked_tasks: set = set()
        for rid, task_id, task_code, run_tok, task_tok in rows:
            over_run = max_run and int(run_tok or 0) > max_run
            over_task = max_task and int(task_tok or 0) > max_task
            if not over_run and not over_task:
                continue
            await session.execute(
                sa.text(
                    "UPDATE task_run SET stop_requested_at = now() "
                    "WHERE id = :r AND stop_requested_at IS NULL"
                ),
                {"r": rid},
            )
            marked += 1
            weight_note = f" (кэш ×{cache_w:g})" if cache_w != 1.0 else ""
            which = (
                f"прогон {int(run_tok or 0)}{weight_note} из max_tokens_per_run={max_run}"
                if over_run
                else f"задача суммарно {int(task_tok or 0)}{weight_note} "
                f"из max_tokens_per_task={max_task}"
            )
            if task_id in blocked_tasks:
                continue
            blocked_tasks.add(task_id)
            task_obj = await session.get(Task, task_id)
            if task_obj is None:
                continue
            from usecase.task.transition import apply_blocked

            await apply_blocked(
                session,
                task_obj,
                None,
                "Превышен бюджет токенов: задача потратила больше, чем разрешено "
                f"настройками ({which}). Проверьте расход на карточке — нет ли "
                "зацикливания; если задача просто большая, поднимите лимит в настройках "
                "демона. Затем верните задачу в нужный статус.",
                subject_kind="auto",
                rule_code="BUDGET",
            )
            await raise_event(
                session,
                task_code,
                "cycle_not_converging",
                f"Задача {task_code}: превышен бюджет токенов ({which})",
            )
            log.warning("budget stop: %s — %s", task_code, which)
        return marked

    async def _sync_stop_cache(self, session: AsyncSession) -> None:
        """Обновляет in-memory кэш stop_requested_at по всем активным прогонам
        одним пакетным SELECT (FNR-21 FR-9.2)."""
        rids = []
        for rid in self._active:
            try:
                rids.append(uuid.UUID(str(rid)))
            except (ValueError, AttributeError, TypeError):
                continue
        if not rids:
            self._stop_requested_runs = set()
            self._stop_cache_ready = True
            return
        rows = (
            (
                await session.execute(
                    sa.text(
                        "SELECT id::text FROM task_run "
                        "WHERE id = ANY(:rids) AND stop_requested_at IS NOT NULL"
                    ),
                    {"rids": rids},
                )
            )
            .scalars()
            .all()
        )
        self._stop_requested_runs = set(rows)
        self._stop_cache_ready = True

    # --- фаза A: разметка зон ----------------------------------------------

    async def _mark_stop_requests(self, session: AsyncSession) -> int:
        """Запрос на остановку незавершённым не-чат прогонам зон остановки (СТ
        §4.3.1.2 п.2–4). Причина — более конкретная зона: удаление проекта >
        пауза проекта > задача заблокирована > пауза конвейера. Зона «задача
        заблокирована» (инцидент AH-374 22.12: форс-блок человеком не гасил
        активный прогон — он дожигал бюджет на заблокированной задаче).
        Закрытым прогонам запрос не ставится."""
        paused = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'")
            )
        ).scalar_one_or_none() == "true"
        from repository.models import FlowStatus, FlowVersion

        stmt = (
            sa.select(TaskRun, Task, Project, FlowStatus.is_blocking)
            .join(Task, Task.id == TaskRun.task_id)
            .join(Project, Project.id == Task.project_id)
            .join(User, User.id == TaskRun.agent_id)
            .join(FlowVersion, FlowVersion.id == Task.flow_version_id, isouter=True)
            .join(
                FlowStatus,
                sa.and_(
                    FlowStatus.flow_version_id == FlowVersion.id,
                    FlowStatus.status_key == Task.status_key,
                ),
                isouter=True,
            )
            .where(TaskRun.finished_at.is_(None), User.is_chat_bot.is_(False))
        )
        if not paused:  # глобальная зона — все не-чат; иначе — только конкретные
            stmt = stmt.where(
                sa.or_(
                    Project.paused.is_(True),
                    TaskRun.project_deleting.is_(True),
                    FlowStatus.is_blocking.is_(True),
                )
            )
        now = dt.datetime.now(dt.timezone.utc)
        marked = 0
        chronicled: set = set()  # хроника — на задачу, не на прогон
        for run, task, project, status_blocking in (await session.execute(stmt)).all():
            if run.stop_requested_at is not None:
                continue  # запрос уже стоит — время и хронику не трогаем
            if run.project_deleting:
                reason = f"удаление проекта {project.mnemonic}"
            elif project.paused:
                reason = f"пауза проекта {project.mnemonic}"
            elif status_blocking:
                reason = "задача заблокирована"
            else:
                reason = "пауза конвейера"  # глобальная зона
            # условный UPDATE: идемпотентность под гонкой соседнего демона
            await session.execute(
                sa.update(TaskRun)
                .where(TaskRun.id == run.id, TaskRun.stop_requested_at.is_(None))
                .values(stop_requested_at=now)
            )
            if hasattr(self, "_stop_requested_runs"):
                self._stop_requested_runs.add(str(run.id))
            if task.id not in chronicled:
                chronicled.add(task.id)
                session.add(
                    _chronicle(task.id, "stop_requested", f"Работа остановлена человеком: {reason}")
                )
            marked += 1
        return marked

    # --- фаза B: принудительная остановка -----------------------------------

    async def _force_stops(self, session: AsyncSession, cfg: dict[str, str]) -> int:
        """Принудительная остановка прогонов этого демона (СТ §4.3.1.2 п.5–7, 13).
        Сопрограммы вышли — время остановки по факту; не вышли за 60 с — ошибка
        в журнал демона, stopped_at не ставится, повтор на следующем тике."""
        if not self._active:
            return 0
        grace = stop_grace_seconds(cfg)
        can_deliver = getattr(self.runner, "can_deliver_stop", False)
        now = dt.datetime.now(dt.timezone.utc)
        run_ids = []
        for rid in self._active:
            try:
                run_ids.append(uuid.UUID(str(rid)))
            except (ValueError, AttributeError, TypeError):
                continue  # мусорный ключ учёта — шаг не трогает
        rows = (
            await session.execute(
                sa.select(TaskRun, Task, Project)
                .join(Task, Task.id == TaskRun.task_id)
                .join(Project, Project.id == Task.project_id)
                .where(TaskRun.id.in_(run_ids))
            )
        ).all()
        # стоп-кран окна контекста (25.12.2026): явный маркер watermark в логе
        # прогона — перенос работы, а не остановка человеком (честная причина)
        from daemon.scheduler.helpers import is_context_stop

        global_paused = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'")
            )
        ).scalar_one_or_none() == "true"
        ctx_runs = {
            str(run.id)
            for run, _t, _p in rows
            if run.stop_requested_at is not None and await is_context_stop(session, run.id)
        }
        # транзакция закрыта до ожиданий выхода сопрограмм (урок 29.10.2026)
        await session.commit()

        stopped: list[tuple[uuid.UUID, uuid.UUID, str, Task, Project, TaskRun]] = []
        for run, task, project in rows:
            t = self._active.get(str(run.id))
            if t is None or t.done():
                continue  # сопрограмма вышла сама (отчёт агента) — не наша отмена
            if run.stop_requested_at is None:
                continue  # запроса нет — шаг не останавливает
            if run.project_deleting:
                reason = f"удаление проекта {project.mnemonic}"
            elif project.paused:
                reason = f"пауза проекта {project.mnemonic}"
            elif global_paused or str(run.id) not in ctx_runs:
                reason = "пауза конвейера"
            else:
                reason = CONTEXT_STOP_REASON
            force_now = (
                not can_deliver
                or run.project_deleting
                or grace == 0
                or now >= run.stop_requested_at + dt.timedelta(seconds=grace)
            )
            if not force_now:
                continue  # срок ожидания не истёк — агент может завершиться сам
            t.cancel()
            _done, pending = await asyncio.wait({t}, timeout=_FORCE_WAIT_SECONDS)
            if pending:
                log.error(
                    "сопрограмма прогона %s не вышла после отмены за %d с — "
                    "повтор остановки на следующем тике",
                    run.id,
                    _FORCE_WAIT_SECONDS,
                )
                continue  # stopped_at не ставится (правило 13)
            self._active.pop(str(run.id), None)
            self._runs.pop(str(run.id), None)
            stopped.append((run.id, task.id, reason, task, project, run))

        for run_id, task_id, reason, task, project, run in stopped:
            # время фактической остановки: сопрограмма уже вышла; фолбэк, если
            # finally прогона не успел (идемпотентно по stopped_at IS NULL)
            await session.execute(
                sa.update(TaskRun)
                .where(TaskRun.id == run_id, TaskRun.stopped_at.is_(None))
                .values(stopped_at=dt.datetime.now(dt.timezone.utc))
            )
            # закрыть только НЕзакрытый отчётом прогон (гонка «отчёт ↔ cancel»)
            finished = (
                await session.execute(sa.select(TaskRun.finished_at).where(TaskRun.id == run_id))
            ).scalar_one_or_none()
            if finished is None:
                from daemon.questions import close_open_questions

                await close_open_questions(session, str(run_id))
                # СТ FNR_17 §4.3.3.2 п.8 (AH-326): остановка принудительная —
                # приёма отчёта не будет, документ составляет демон
                await self._force_stop_handoff(session, task, project, run, reason)
                ctx_stop = reason == CONTEXT_STOP_REASON
                await release_reservation(
                    session,
                    task_id,
                    str(run_id),
                    "interrupted",
                    reason if ctx_stop else f"Работа остановлена человеком: {reason}",
                    reason_code="context_migration" if ctx_stop else "paused",
                    commit=False,
                )
        if stopped:
            await session.commit()
        return len(stopped)

    async def _force_stop_handoff(
        self, session: AsyncSession, task: Task, project: Project, run: TaskRun, reason: str
    ) -> None:
        """Запасной документ передачи при принудительной остановке (СТ FNR_17
        §4.3.3.2 п.8, AH-326): демон составляет его из фактов прогона — время
        работы, открытые пункты чеклиста, состояние рабочей копии, последние
        действия — с пометкой «Составлен демоном» и сохраняет в оба места общим
        сохранителем (HandoffMixin._save_handoff_document: файл
        `.harness/handoffs/<код>.md` + запись kind=handoff версии max+1), с
        ветвлениями п.9/п.10 (каталог недоступен / у проекта нет пути — запись
        есть, пометка о файле в хронике). Сбой составления не блокирует
        закрытие прогона: откатывается только savepoint (AH-303 — ORM-объекты
        после отката не трогаются, значения сняты строками до составления).
        Ручной перехват (ФТ-ah-32) сюда не доходит — стоп-запроса нет."""
        # значения — до savepoint: после отката ORM-объекты не читаются
        task_id = task.id
        task_code = str(task.code)
        agent_id = run.agent_id
        # cwd — контейнерный путь (НАХОДКА-1 qa_report v2): project.path в БД
        # хранится «как на компьютере», сырой путь в контейнере демона не
        # существует — git падал и факт «Состояние рабочей копии» деградировал
        # до «неизвестно». Та же формула, что у cwd прогона (run.py) и файла
        # документа (_document_path)
        from infrastructure.paths import host_to_container, task_repo_root

        cwd = host_to_container(task_repo_root(project.path, task.repo_path))
        try:
            async with session.begin_nested():
                text = await _fallback_document(session, task, run, cwd, None)
                file_path, ver, file_note = await self._save_handoff_document(
                    session, task, text, agent_id
                )
                where = f", файл {file_path}" if file_path else ""
                session.add(
                    _chronicle(
                        task_id,
                        "agent",
                        f"Документ передачи составлен демоном "
                        f"(принудительная остановка: {reason}) — запись handoff v{ver}{where}",
                    )
                )
                if file_note:
                    session.add(_chronicle(task_id, "agent", file_note))
        except Exception:  # noqa: BLE001 — документ не роняет закрытие прогона
            log.warning(
                "запасной документ передачи не составлен (%s, причина: %s)",
                task_code,
                reason,
                exc_info=True,
            )

    async def _mark_stopped_at(self, run_id) -> None:
        """Best-effort отметка фактической остановки (СТ §4.3.1.2 п.9): момент
        РЕАЛЬНОГО выхода сопрограммы прогона. Вызывается из внешнего finally
        `_run_task` — отдельная короткая сессия, сбой не роняет прогон.
        Основной путь закрытия остановленного прогона — _accept_stopped_run
        (AH-288); finally покрывает остаточные выходы (stale-гвард, сбой приёма)
        и случай «агент успел закрыться сам в окне срока»."""
        if not run_id:
            return
        try:
            async with self._maker() as s:
                await s.execute(
                    sa.text(
                        "UPDATE task_run SET stopped_at = now() "
                        "WHERE id = :r AND stop_requested_at IS NOT NULL AND stopped_at IS NULL"
                    ),
                    {"r": str(run_id)},
                )
                await s.commit()
        except Exception:  # noqa: BLE001 — finally не роняет прогон
            log.warning("mark stopped_at failed for %s", run_id, exc_info=True)
