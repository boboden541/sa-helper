"""Ядро планировщика: цикл тика и автоматика статусов (СТ §4.3.1).

Человек работает параллельно, не ожидая демона: ручные операции идут через API,
демон только запускает агентов и ведёт автоматику.
"""

from __future__ import annotations

import asyncio
import logging

import sqlalchemy as sa
from repository.models import Assignment, FlowStatus, Task, TaskType, User
from repository.project_queries import project_conveyor_states
from sqlalchemy.ext.asyncio import AsyncSession

from daemon.bridge import sync_bridge
from daemon.config import load_daemon_settings
from daemon.scheduler.branch_flow import BranchFlowMixin
from daemon.scheduler.create_tasks_tool import CreateTasksToolMixin
from daemon.scheduler.handoff import HandoffMixin
from daemon.scheduler.helpers import (
    _chronicle,
    _next_retry_at,
    active_run_id,
    blocked_reason_from_summary,
    targeted_retry_block,
    task_id_by_code,
)
from daemon.scheduler.launch import LaunchMixin
from daemon.scheduler.oracle_records import OracleRecordsMixin
from daemon.scheduler.qa_lifecycle import QaLifecycleMixin
from daemon.scheduler.reports import ReportMixin
from daemon.scheduler.run import RunMixin
from daemon.scheduler.stack_ops import StackOpsMixin
from daemon.scheduler.stall_watch import StallWatchMixin
from daemon.scheduler.stamp_queue import StampQueueMixin
from daemon.scheduler.stops import StopsMixin
from daemon.scheduler.story_pack import StoryPackMixin
from daemon.scheduler.support import SupportMixin
from daemon.scheduler.ticks import TicksMixin
from daemon.scheduler.usage_tools import UsageMixin
from daemon.scheduler.verification import VerificationMixin

__all__ = [
    "Daemon",
    "_chronicle",
    "_next_retry_at",
    "active_run_id",
    "blocked_reason_from_summary",
    "targeted_retry_block",
    "task_id_by_code",
]


class Daemon(
    TicksMixin,
    StampQueueMixin,
    LaunchMixin,
    RunMixin,
    SupportMixin,
    BranchFlowMixin,
    ReportMixin,
    StackOpsMixin,
    VerificationMixin,
    CreateTasksToolMixin,
    UsageMixin,
    OracleRecordsMixin,
    QaLifecycleMixin,
    HandoffMixin,
    StopsMixin,
    StallWatchMixin,
    StoryPackMixin,
):
    def __init__(self, sessionmaker, runner) -> None:
        self._maker = sessionmaker
        self.runner = runner
        # ключ всего — run_id (режим parallel: у задачи несколько одновременных
        # прогонов разных агентов; AC-4.4.3.1, анализ 03.11.2026)
        self._active: dict[str, asyncio.Task] = {}  # run_id -> asyncio.Task
        self._runs: dict[str, dict] = {}  # run_id -> {task_code, status_key, agent_id, task_id}
        # FNR-21 FR-9.2: in-memory кэш отметок stop_requested_at (1 пакетный запрос
        # за тик вместо SELECT на каждый вызов инструмента агента)
        self._stop_requested_runs: set[str] = set()
        self._stop_cache_ready: bool = False

    async def tick(self) -> dict:
        async with self._maker() as session:
            cfg = await load_daemon_settings(session)
            summary: dict[str, object] = {
                "launched": 0,
                "blocked_no_agent": 0,
                "mirrored": 0,
                "heartbeat_lost": 0,
                "paused": False,
                "bridge": None,
            }
            await self._touch_active(session)
            summary["heartbeat_lost"] = await self._sweep_dead_runs(session, cfg)
            # страховка зависших слотов запусков (AH-305, инцидент 11.12.2026):
            # done-таски и прогоны, закрытые/отсутствующие в БД, вычищаются до
            # отбора кандидатов — иначе молчаливый break по len(_active) >=
            # max_parallel глушит очередь; сбой шага не роняет тик
            try:
                summary["slots_reaped"] = await self._sweep_stale_slots(session)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "свип слотов не удался (%s) — повтор следующим тиком", err
                )
                summary["slots_reaped"] = "error"
            # шаг остановки прогонов (СТ FNR_17 §4.3.1, AH-286): до ветки
            # глобальной паузы — работает в обоих ветках, и до отбора
            # кандидатов (_launch_ready). Ключи — плоские int: лог главного
            # цикла печатает summary при любом truthy значении
            (
                summary["stop_requested"],
                summary["stopped"],
            ) = await self._tick_stops(session, cfg)
            # глобальный пульс демона для compose-healthcheck (анализ 06.11:
            # у daemon-контейнера healthcheck не было вовсе)
            await session.execute(
                sa.text(
                    "INSERT INTO app_setting (key, value) VALUES ('daemon:heartbeat', "
                    "to_char(now() at time zone 'utc', 'YYYY-MM-DD\"T\"HH24:MI:SS.US')) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
                )
            )
            await session.commit()
            # аудит критических настроек демона (FNR_18 4.1.1-доп): внешняя
            # мутация (SQL мимо API, правка в БД) попадает в журнал настроек
            # в течение одного тика; сбой шага не роняет тик
            try:
                summary["settings_changed"] = await self._tick_settings_audit(session)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "аудит настроек не удался (%s) — повтор следующим тиком", err
                )
                summary["settings_changed"] = "error"
            # уборка ресурсов проб по реестру (FNR_18 4.2.3): прогоны, закрытые
            # в окне, с открытыми записями qa_resource — любой исход закрытия;
            # сбой шага не роняет тик, неудачные ресурсы остаются открытыми
            try:
                reaped = await self._tick_qa_cleanup(session)
                summary["reaped"] = len(reaped.get("reaped") or [])
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "уборка ресурсов не удалась (%s) — повтор следующим тиком", err
                )
                summary["reaped"] = "error"
            # пауза конвейера (решение владельца 28.10.2026 «подержать задачу
            # в конкретном статусе»): замораживается ВСЯ автоматика статусов —
            # зеркала историй и автоблокировка не исполняются, статусы
            # фиксируются до возобновления. Heartbeat/очистка живут.
            paused = (
                await session.execute(
                    sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'")
                )
            ).scalar_one_or_none() == "true"
            summary["paused"] = paused
            if paused:
                summary["launched"] = 0  # рубильник: новых агентов не запускаем
                # проверка пути проектов исполняется и на паузе (СТ §4.2.1.2.1,
                # AC-4.2.1.7): состояние пути — не автоматика статусов
                try:
                    summary["project_paths"] = await self._tick_project_paths(session, cfg)
                except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                    logging.getLogger("daemon").warning(
                        "проверка пути проектов не удалась (%s) — повтор следующим тиком", err
                    )
                    summary["project_paths"] = "error"
                summary["interrupted"] = await self._check_interrupts(session)
                await self._retention_tick(session)
                return summary
            # Единый расчёт состояния проектов за тик (СТ FNR_17 §4.2.2.2.1):
            # снапшот читается РОВНО один раз и служит всему тику — отбор
            # кандидатов и три правила автоматики решают по одному состоянию
            # проектов (иначе отбор и правила разошлись бы по времени).
            # Точка — после ветки глобальной паузы: она правила не исполняет,
            # снапшот там не нужен. Результат шага проверки пути (_tick_project_paths
            # ниже) входит в силу со СЛЕДУЮЩЕГО тика — перечитывать снапшот после
            # него запрещено (штатная задержка ≤ 1 тик по НФТ §4.2.1.5.2).
            standing = await project_conveyor_states(session)
            summary["blocked_no_agent"] = await self._block_unassigned(session, standing)
            summary["mirrored"] = await self._tick_mirroring(session, standing)
            summary["unblocked"] = await self._tick_unblock(session, standing)
            # проверка пути проектов (СТ FNR_17 §4.2.1.2): до отбора кандидатов —
            # состояние пути читает 4.2.2; сбой шага не роняет тик
            # (по образцу flap-watch/bridge)
            try:
                summary["project_paths"] = await self._tick_project_paths(session, cfg)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "проверка пути проектов не удалась (%s) — повтор следующим тиком", err
                )
                summary["project_paths"] = "error"
            # предохранитель циклов автозеркала — только сигнал, не чаще раза в 5 минут
            if not getattr(self, "_flap_watch_at", None):
                self._flap_watch_at = 0.0
            import time as _time

            if _time.monotonic() - self._flap_watch_at >= 300:
                self._flap_watch_at = _time.monotonic()
                try:
                    await self._tick_flap_watch(session, cfg)
                except Exception as err:  # noqa: BLE001 — сигнал не роняет тик
                    logging.getLogger("daemon").warning(
                        "flap-watch не удался (%s) — повтор в следующем окне", err
                    )
            # мост LiteLLM: конфиг маршрутов по openai-подключениям (Шаг 1
            # мультипротокола) — при изменении подключений перезаписывается
            # до запуска новых агентов. Сбой моста не роняет тик (лог + ретрай
            # следующим тиком: хэш обновляется только после успешного рестарта)
            try:
                summary["bridge"] = await sync_bridge(session)
            except Exception as err:  # noqa: BLE001 — мост не должен ронять тик
                logging.getLogger("daemon").warning(
                    "мост LiteLLM: sync не удался (%s) — повтор следующим тиком", err
                )
                summary["bridge"] = "error"
            # стековые операции (FNR_18 4.2.5) — ДО запуска новых агентов:
            # окно = пустой конвейер, запуск новых в этом же тике закрыл бы окно
            try:
                summary["stack_ops"] = await self._tick_stack_ops(session, cfg)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "стековые операции не удались (%s) — повтор следующим тиком", err
                )
                summary["stack_ops"] = "error"
            # наблюдаемость молчаливого стопа очереди (AH-305): занятый лимит
            # параллелизма без живых прогонов в БД — уведомление владельцу;
            # сбой шага не роняет тик
            try:
                summary["stuck_slots"] = await self._tick_stuck_slots(session, cfg)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "проверка зависших слотов не удалась (%s) — повтор следующим тиком", err
                )
                summary["stuck_slots"] = "error"
            # печать верификации (13.12): статусы ревью/теста проходят без
            # агентов по действующей печати; отложенные слияния — очередь.
            # Сбой шага не роняет тик
            try:
                summary["stamp_fast_path"] = await self._tick_stamp_fast_path(session)
                summary["merge_queue"] = await self._tick_merge_queue(session)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "печать/очередь слияний не удались (%s) — повтор следующим тиком", err
                )
                summary["stamp_fast_path"] = "error"
            summary["launched"] = await self._launch_ready(session, cfg, standing)
            summary["interrupted"] = await self._check_interrupts(session)
            # ночной дозор осиротевших ресурсов проб (FNR_18 4.2.4): раз в сутки,
            # по образцу ретеншна; сбой не роняет тик
            try:
                sweep = await self._tick_qa_orphan_sweep(session)
                summary["orphan_sweep"] = len(sweep.get("registry") or []) + len(
                    sweep.get("containers") or []
                )
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                logging.getLogger("daemon").warning(
                    "ночной дозор не удался (%s) — повтор следующим тиком", err
                )
                summary["orphan_sweep"] = "error"
            # дозор застоя истории (26.12.2026): дети стоят > N мин — уведомление
            try:
                summary["story_stall"] = await self._tick_story_stall(session, cfg)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                await session.rollback()
                logging.getLogger("daemon").warning("дозор застоя не удался (%s)", err)
            # пакет приёмки истории (FNR-22 4.2.5): перезапуск брошенной пачки
            # ветки истории, отказ гейта перед ПСИ — запись и уведомление
            try:
                summary["story_pack"] = await self._tick_story_pack(session)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                await session.rollback()
                logging.getLogger("daemon").warning("пакет истории: тик не удался (%s)", err)
            # стенды закрытых задач — уборка (25.12.2026)
            try:
                summary["stands_reaped"] = await self._reap_closed_task_stands(session)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                await session.rollback()
                logging.getLogger("daemon").warning("уборка стендов не удалась (%s)", err)
            # утренняя сводка вместо ночных вопросов (решение владельца 25.12)
            try:
                from daemon.scheduler.digest import tick_daily_digest

                summary["digest"] = await tick_daily_digest(session, cfg)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                await session.rollback()
                logging.getLogger("daemon").warning("сводка за сутки не удалась (%s)", err)
            # файлы-магниты (СТ FNR-22 4.6.3): пересчёт раз в сутки на проект
            try:
                from daemon.scheduler.magnets import tick_magnets

                summary["magnets"] = await tick_magnets(session, cfg)
            except Exception as err:  # noqa: BLE001 — шаг не роняет тик
                await session.rollback()
                logging.getLogger("daemon").warning("пересчёт магнитов не удался (%s)", err)
            await self._retention_tick(session)
            return summary

    async def tick_seconds(self, fallback: int) -> int:
        """Интервал сна цикла из app_setting daemon.tick_seconds (перечитывается
        каждый цикл — правка настройки применяется без перезапуска демона).
        При сбое чтения/нечисловом значении — прошлый интервал."""
        try:
            async with self._maker() as session:
                cfg = await load_daemon_settings(session)
            return max(1, int(cfg["daemon.tick_seconds"]))
        except Exception:  # noqa: BLE001 — конфиг не должен ронять цикл демона
            return fallback

    # --- блокировки и автоматика -------------------------------------------

    async def _block_unassigned(self, session: AsyncSession, standing: dict | None = None) -> int:
        """Задача на «рабочем» статусе без назначенного агента → blocked (ФТ-ah-63).

        «Рабочий» статус определяют ДАННЫЕ flow: класс стадии (kind) —
        decomposition/review/acceptance ждут агента, остальные (final,
        незаданные) — нет. Статусы не зашиты в код: владелец добавляет
        терминальные/приёмочные статусы в редакторе flow, и правило
        применяется без правок демона (инцидент 09.12.2026: пользовательский
        терминальный «Завершено» ловил AUTO_BLOCK, т.к. литеральный список
        «не-рабочих» статусов его не знал). Статусы историй управляются
        зеркалом M1–M6 — истории не автоблокируются (решение 28.10.2026).

        Правило не срабатывает по задачам «стоящих» проектов (СТ FNR_17
        §4.2.2.2.4): стоящий = пауза ∪ архив (§4.2.2.1.2); проект с
        недоступным путём правило НЕ замораживает. standing — снапшот
        проекта_conveyor_states за тик; None → правило читает его само
        (прямые вызовы в тестах)."""
        from domain.flow.behaviors import (
            K_ACCEPTANCE,
            K_REVIEW,
            K_WORK,
        )

        if standing is None:
            standing = await project_conveyor_states(session)
        agent_stage_kinds = (K_WORK, K_REVIEW, K_ACCEPTANCE)
        rows = (
            await session.execute(
                sa.select(Task, TaskType.key.label("type_key"))
                .join(TaskType, TaskType.id == Task.task_type_id)
                .join(
                    FlowStatus,
                    sa.and_(
                        FlowStatus.flow_version_id == Task.flow_version_id,
                        FlowStatus.status_key == Task.status_key,
                    ),
                )
                .where(
                    FlowStatus.kind.in_(agent_stage_kinds),
                    TaskType.key != "story",
                )
            )
        ).all()
        blocked = 0
        for task, _type_key in rows:
            # заморозка правила (СТ FNR_17 §4.2.2.2.4): «стоящий» проект —
            # пауза ∪ архив; задача без проекта (NULL) — как раньше
            st = standing.get(task.project_id)
            if st is not None and (st.state.paused or st.state.archived):
                continue
            has_agent = (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(Assignment)
                    .join(User, User.id == Assignment.user_id)
                    .where(
                        Assignment.task_type_id == task.task_type_id,
                        Assignment.status_key == task.status_key,
                        User.user_type == "agent",
                        User.is_service.is_(False),
                    )
                )
            ).scalar_one()
            if has_agent:
                continue
            from usecase.task.transition import apply_blocked

            from daemon.scheduler.block_reason import status_label

            label = await status_label(session, task, task.status_key)
            await apply_blocked(
                session,
                task,
                None,
                f"Задачу некому взять: на этап «{label}» не назначен ни один агент. "
                "Назначьте агента в настройках («Агенты и назначения») и верните задачу "
                "в работу.",
                subject_kind="auto",
                rule_code="AUTO_BLOCK",
            )
            blocked += 1
        await session.commit()
        return blocked
