"""Прогон задачи агентом: контекст, сессии SDK, таймауты, resume.

Вынесено из scheduler.py (рефакторинг 04.11.2026 — лимит 800 строк);
поведение не менялось. Миксин RunMixin подключается в Daemon (core).
"""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from repository.models import Task, User

from daemon.runner.agent_runner import is_provider_unreachable
from daemon.runner.reservation import release_reservation
from daemon.scheduler.handoff import handoff_document_block, last_interrupt_run_id
from daemon.scheduler.helpers import (
    GATE_RETRY_CODES,
    HANDOFF_OUTCOMES,
    _chronicle,
    acceptance_work_timeout,
    active_run_id,
    git_diff_stat_summary,
    handoff_lines,
    log,
    targeted_retry_block,
    task_id_by_code,
)


class RunMixin:
    async def _run_task(
        self,
        task_code: str,
        agent_id,
        status_key: str,
        cfg: dict[str, str],
        run_id: str | None = None,
    ) -> None:
        """Резерв получен: собрать контекст, запустить агента, применить результат.

        Подготовка — в короткоживущей сессии; пока агент работает, открытых
        транзакций не держим: долгая idle-in-transaction вставала в очередь
        перед UPDATE пульса/резерва и замораживала тики демона (инцидент
        29.10.2026: демон молчал 15 минут, пульс и свип встали за её блокировкой)."""

        try:
            async with self._maker() as session:
                task = (
                    await session.execute(sa.select(Task).where(Task.code == task_code))
                ).scalar_one()
                agent = await session.get(User, agent_id)
                profile = (
                    (
                        await session.execute(
                            sa.text(
                                "SELECT role, model, allowed_tools, mcp_servers, agent_dir, skills "
                                "FROM agent_profile WHERE user_id = :u"
                            ),
                            {"u": str(agent_id)},
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                # персона агента = имя; роль осталась описанием в интерфейсе,
                # методология — скиллом, вызываемым первой строкой промта
                # (скилл-первый запуск, решение владельца 09.11.2026)
                persona = agent.name[:300]

                worktree = await self._ensure_worktree(session, task)

                from daemon.runner.agent_runner import RunRequest
                from daemon.scheduler.log_buffer import RunLogBuffer

                run_id = run_id or await active_run_id(session, task.id)
                log_buf = RunLogBuffer(self._maker, run_id)

                async def on_event(
                    kind: str, text: str | None = None, data: dict | None = None
                ) -> None:
                    if kind == "system" and data and data.get("session_id"):
                        # SDK-сессия прогона — для resume после «лимит ходов/таймаут»
                        async with self._maker() as ss:
                            await ss.execute(
                                sa.text("UPDATE task_run SET session_id = :s WHERE id = :r"),
                                {"s": str(data["session_id"])[:64], "r": str(run_id)},
                            )
                            await ss.commit()
                    if kind == "usage" and data:
                        # накопительные значения за прогон: GREATEST защищает от
                        # перетирания данных прокси /v1/* частичными данными SDK
                        # (FNR-21 FR-6.1); контекст клампится окном подключения —
                        # кумулятивные отчёты провайдера (инцидент 21.12.2026:
                        # 4M вместо ~100K, watermark слеп)
                        ctx = int(data.get("last_context", 0) or 0)
                        ctx_cap = int((provider or {}).get("context_window_tokens") or 200000)
                        async with self._maker() as su:
                            await su.execute(
                                sa.text(
                                    "UPDATE task_run SET "
                                    "input_tokens = GREATEST(input_tokens, :i), "
                                    "output_tokens = GREATEST(output_tokens, :o), "
                                    "cache_tokens = GREATEST(cache_tokens, :c), "
                                    "last_context_tokens = GREATEST("
                                    "COALESCE(last_context_tokens, 0), "
                                    "LEAST(CAST(:ctx AS integer), "
                                    "CAST(:cap AS integer))) "
                                    "WHERE id = :r"
                                ),
                                {
                                    "i": int(data.get("input", 0)),
                                    "o": int(data.get("output", 0)),
                                    "c": int(data.get("cache", 0)),
                                    "ctx": ctx,
                                    "cap": ctx_cap,
                                    "r": str(run_id),
                                },
                            )
                            await su.commit()
                        return
                    await log_buf.append(kind, text=text, data=data)

                from infrastructure.paths import host_to_container, task_repo_root

                # приоритет: свой путь агента → глобальная папка инструментов (одна на все проекты)
                agent_dir = (
                    (profile or {}).get("agent_dir")
                    or (cfg.get("agents.tools_dir") or "").strip()
                    or None
                )
                # cwd прогона: worktree этапа разработки, иначе целевой репозиторий
                # (мультирепозиторий: task.repo_path, как в merge_task_branch) —
                # агент не должен блуждать по /app контейнера в поисках кода
                proj_row = (
                    await session.execute(
                        sa.text("SELECT path, base_branch FROM project WHERE id = :i"),
                        {"i": str(task.project_id)},
                    )
                ).first()
                project_path = proj_row[0] if proj_row else None
                base_branch = (proj_row[1] if proj_row else None) or "main"
                root = task_repo_root(project_path, task.repo_path)
                # свежий код (решение владельца 11.12.2026): перед прогоном
                # базовая ветка сливается В ветку задачи — ревьюер и тестировщик
                # работают с актуальным main, а не со срезом на момент старта
                # задачи. Конфликт слияния разрешает сам агент (блок в контексте
                # ниже); грязная копия не трогается — в ней незакоммиченный след.
                from infrastructure.git.worktree import sync_task_branch

                from daemon.scheduler.verification import _status_meta

                kind, has_gate = await _status_meta(session, task)
                sync_conflict: list[str] = []
                if worktree and project_path and kind in ("work", "review", "acceptance"):
                    sync = await sync_task_branch(
                        host_to_container(str(project_path)),
                        task.code,
                        base_branch,
                        task.repo_path,
                    )
                    if sync.get("synced"):
                        session.add(
                            _chronicle(
                                task.id,
                                "auto",
                                f"Ветка задачи синхронизирована с «{base_branch}» "
                                f"(auto-sync, {str(sync.get('commit'))[:10]})",
                            )
                        )
                    elif sync.get("reason") == "conflict":
                        sync_conflict = sync.get("files") or []
                        session.add(
                            _chronicle(
                                task.id,
                                "auto",
                                f"Догон «{base_branch}» в ветку задачи: конфликт — "
                                f"разрешение передано агенту "
                                f"({', '.join(sync_conflict[:5]) or 'файлы недоступны'})",
                            )
                        )
                    elif sync.get("reason") == "dirty":
                        # видимая причина пропуска: раньше тихий пропуск
                        # отключал автодогон незаметно (AH-301, 14.12.2026)
                        session.add(
                            _chronicle(
                                task.id,
                                "auto",
                                f"Догон «{base_branch}» пропущен: незакоммиченные "
                                f"изменения копии пересекаются с {base_branch} — "
                                f"сливание отклонил git (в ветке останется устаревший "
                                f"срез, конфликт возможен при слиянии в main)",
                            )
                        )
                # resume: прошлый прогон той же задачи оборвался лимитом ходов
                # или таймаутом — продолжаем его SDK-сессию (наработка в разговоре
                # сохраняется; бюджет ходов у запроса свой, лестница ретраев
                # ограничивает цепочку). Инфра-сбои и обычные failed — свежий лист.
                # прицельный перепрогон: прошлый failed — отказ ЛЮБОГО гейта
                # (раньше только чеклист-коды; evidence/unknowns/artifact
                # повторяли весь этап целиком ради одной причины отказа)
                last_denied = (
                    await session.execute(
                        sa.text(
                            "SELECT reason_code, detail FROM task_run "
                            "WHERE task_id = :t AND outcome = 'failed' "
                            "AND reason_code = ANY(:codes) "
                            "ORDER BY started_at DESC LIMIT 1"
                        ),
                        {"t": str(task.id), "codes": sorted(GATE_RETRY_CODES)},
                    )
                ).first()
                # телеметрия стенда (ФТ-FNR14-05): факт доступности сервисов
                # манифест stand.json — в БД до старта прогона (анализ 06.11:
                # колонки были мёртвыми). НЕ гейтит запуск — решение за владельцем
                await self._verify_stand(session, task)
                # FNR-21 FR-6.3: лёгкий старт — прошлый прогон ЭТОГО ЖЕ этапа
                # закрылся миграцией контекста: компактный контекст (≤15K токенов
                # на первый ход) + капсула секцией Handoff (ниже) + дифф ветки
                mig_prev = (
                    await session.execute(
                        sa.text(
                            "SELECT id FROM task_run WHERE task_id = :t "
                            "AND reason_code = 'context_migration' AND status_key = :sk "
                            "ORDER BY started_at DESC LIMIT 1"
                        ),
                        {"t": str(task.id), "sk": status_key},
                    )
                ).first()
                base_ctx = await self._context_md(session, task, light=bool(mig_prev))
                if mig_prev:
                    diff_stat = await git_diff_stat_summary(
                        str(worktree) if worktree else (host_to_container(root) if root else None),
                        base_branch,
                    )
                    if diff_stat:
                        base_ctx += (
                            "\n\n## Текущий дифф ветки задачи (git diff --stat)\n" + diff_stat
                        )
                # FNR-21 FR-5.3: пробная среда (клон/песок) поднимается демоном
                # до прогона тестировщика; секция адресов — в контекст
                qa_section = await self._ensure_qa_environment(
                    session,
                    task,
                    str(run_id) if run_id else None,
                    cfg,
                    str(worktree) if worktree else (host_to_container(root) if root else None),
                )
                if qa_section:
                    base_ctx += "\n\n" + qa_section
                denied_block: str | None = None
                if last_denied is not None:
                    open_items: list[dict] = []
                    if (last_denied.reason_code or "").startswith("checklist"):
                        open_items = [
                            dict(r)
                            for r in (
                                await session.execute(
                                    sa.text(
                                        "SELECT ci.kind AS kind, ci.position AS position, "
                                        "ci.text AS text, ci.status AS status "
                                        "FROM checklist_item ci "
                                        "JOIN checklist c ON c.id = ci.checklist_id "
                                        "WHERE c.task_id = :t "
                                        "AND ci.status NOT IN ('done', 'closed') "
                                        "ORDER BY c.kind, ci.position"
                                    ),
                                    {"t": str(task.id)},
                                )
                            )
                            .mappings()
                            .all()
                        ]
                    denied_block = targeted_retry_block(
                        (last_denied.detail or "").strip(),
                        open_items,
                        denial_code=last_denied.reason_code,
                    )
                    if denied_block:
                        base_ctx = base_ctx + "\n\n" + denied_block
                if sync_conflict:
                    base_ctx += (
                        "\n\n## Синхронизация ветки с основной — конфликт (важно)\n"
                        f"Перед прогоном демон не смог слить «{base_branch}» в ветку "
                        f"задачи — конфликт в файлах: "
                        f"{', '.join(sync_conflict) or '(список недоступен)'}.\n"
                        "Разреши конфликт сам и продолжай работу этапа на объединённом "
                        "коде: `git merge main`, устрани маркеры `<<<<<<<` (ЧУЖИЕ секции "
                        "из main не выбрасывай — объединяй обе стороны), `git add`, "
                        "`git commit` с осмысленным сообщением."
                    )

                # handoff следующего прогона (СТ FNR_17 §4.3.4): последний
                # закрытый прогон — обрыв ЭТОГО ЖЕ агента на том же статусе
                # (хвост чужого агента вводил в заблуждение), фолбэк — любой
                last_run_id = await last_interrupt_run_id(session, task.id, agent_id, status_key)
                if last_run_id:
                    # прогон закрыт кодом handoff|paused и документ записан —
                    # в контекст идёт секция «Handoff — документ предыдущего
                    # агента» с ПОЛНЫМ текстом записи из БД (файл не читается),
                    # блока последних действий нет (§4.3.4.1, §4.3.4.2)
                    doc_block = await handoff_document_block(session, task.id, last_run_id)
                else:
                    doc_block = None
                if doc_block:
                    base_ctx += "\n\n" + doc_block
                elif last_run_id:
                    # обрыв без документа (лимит ходов/таймаут/нет отчёта) —
                    # прежний запасной блок: последние действия ПРЕДЫДУЩЕГО
                    # ПРОГОНА с командами из data.input (раньше только имена
                    # инструментов — продолжать не с чего)
                    lines = await handoff_lines(session, last_run_id)
                    if lines:
                        base_ctx += (
                            "\n\n## Handoff — последние действия предыдущего агента "
                            "(сессия оборвана; продолжай с этого места)\n" + "\n".join(lines)
                        )
                # FNR-21 FR-2: умный --resume с коротким дельта-промтом для отказов
                # гейта, no_report, ранних обрывов и свежего возврата на доработку
                from daemon.scheduler.live_tools import (
                    checklist_sync_factory,
                    default_checklist_kind,
                    validate_report_factory,
                )
                from daemon.scheduler.resume import (
                    build_resume_delta_prompt,
                    select_resume_candidate,
                )

                resume_plan = await select_resume_candidate(
                    session, task.id, agent_id, status_key, cfg, status_kind=kind
                )
                resume_sid = resume_plan.session_id if resume_plan else None
                resume_prompt = (
                    await build_resume_delta_prompt(
                        session,
                        task,
                        resume_plan,
                        denied_block=denied_block,
                        sync_conflict=sync_conflict,
                        base_branch=base_branch,
                    )
                    if resume_plan
                    else None
                )
                provider = await self._provider_for(session, agent_id)
                if provider and run_id:
                    # FNR-21 FR-7.3: фиксируем фактическую модель и подключение прогона
                    await session.execute(
                        sa.text(
                            "UPDATE task_run SET model_used = :m, connection_name = :cn "
                            "WHERE id = :r"
                        ),
                        {
                            "m": (provider.get("model") or "")[:128] or None,
                            "cn": (provider.get("connection_name") or "")[:64] or None,
                            "r": str(run_id),
                        },
                    )
                    await session.commit()
                # FNR-21 FR-8.1: spill-каталог полных выводов — в .harness
                # корня проекта (переживает удаление worktree задачи)
                project_root, _ = await self._task_cwd(session, task)
                req_kwargs: dict = dict(
                    task_code=task_code,
                    persona=persona,
                    context_md=base_ctx,
                    worktree_path=worktree,
                    cwd_path=None if worktree else (host_to_container(root) if root else None),
                    provider=provider,
                    timeouts={
                        "start": int(cfg["daemon.timeout_start_seconds"]),
                        # acceptance_budget (ФНР-16) перекрывает work-лимит
                        "work": await acceptance_work_timeout(session, task, cfg),
                        # FNR-21 FR-6.4: idle-таймаут тишины модели после init
                        "turn_idle": int(cfg.get("daemon.timeout_turn_idle_seconds") or 0),
                    },
                    # модель прогона = effective_model из _provider_for
                    # (profile.model or conn.model, идёт в ANTHROPIC_MODEL через _sdk_env)
                    model=None,
                    mcp_servers=(profile or {}).get("mcp_servers"),
                    max_turns=int(cfg.get("daemon.max_turns") or 200),
                    resume_session_id=resume_sid,
                    resume_prompt=resume_prompt,
                    soft_turns=int(cfg.get("daemon.soft_turns") or 0) or None,
                    run_id=str(run_id) if run_id else None,
                    command_timeout_seconds=int(cfg.get("daemon.command_timeout_seconds") or 300),
                    on_event=on_event,
                )
                if run_id and project_root:
                    proj_cont = host_to_container(project_root)
                    req_kwargs["outputs_dir"] = f"{proj_cont}/.harness/run-outputs/{run_id}"
                    req_kwargs["outputs_agent_root"] = proj_cont
                    req_kwargs["outputs_root_host"] = project_root
                req_kwargs["tool_output_max_chars"] = int(
                    cfg.get("daemon.tool_output_max_chars") or 0
                )
                req_kwargs["read_output_max_chars"] = int(
                    cfg.get("daemon.read_output_max_chars") or 0
                )
                # FNR-21 FR-6.2: пороги watermark-миграции контекста
                req_kwargs["watermark"] = {
                    "handoff": int(cfg.get("daemon.context_handoff_tokens") or 0),
                    "hard": int(cfg.get("daemon.context_hard_stop_tokens") or 0),
                    "grace": int(cfg.get("daemon.grace_migration_turns") or 5),
                    "max_run_tokens": int(cfg.get("daemon.max_tokens_per_run") or 0),
                    "max_task_tokens": int(cfg.get("daemon.max_tokens_per_task") or 0),
                }
                if profile and profile.get("allowed_tools"):
                    req_kwargs["allowed_tools"] = tuple(profile["allowed_tools"])
                if agent_dir:  # в БД путь как на компьютере; раннеру нужен контейнерный
                    req_kwargs["agent_dir"] = host_to_container(agent_dir)
                skill_names = [s for s in ((profile or {}).get("skills") or []) if s]
                if skill_names:  # явно назначенные скиллы — в промт прогона (вариант 4)
                    req_kwargs["skills_md"] = tuple(
                        await self._registry_skills_md(session, skill_names)
                    )
                    # имена — для скилл-первого запуска: первый скилл вызовом
                    req_kwargs["skills"] = tuple(skill_names)
                req = RunRequest(**req_kwargs)
                # внешние оракулы и диалог (0021): инструменты прогона и политика команд
                run_cwd = str(worktree) if worktree else (host_to_container(root) if root else None)
                req.ask_person = self._ask_person_factory(task, agent_id, run_id, cfg)
                req.command_ask = self._command_ask_factory(task, agent_id, run_id, cfg)
                req.command_policy = await self._command_policy_for(session, task, cfg)
                req.self_check = self._self_check_factory(
                    task,
                    run_id,
                    project_root,
                    run_cwd,
                    status_key,
                    kind,
                    cfg,
                    has_gate,
                    base_branch=base_branch,
                )
                # создание подзадач истории по ходу работы (AH-196): инструмент
                # «harness» подключается раннером только при непустом колбэке
                req.create_tasks = self._create_tasks_factory(task, agent_id)
                # регистрация ресурсов пробы (FNR_18 4.2.2): перечень созданного
                # переживает смерть сессии — уборка и дозор работают по реестру
                req.resource_register = self._resource_register_factory(task, run_id)
                # FNR-21 FR-1.3 + FR-3.2: живой чеклист и структурированная сдача отчёта
                req.checklist_sync = checklist_sync_factory(
                    self._maker, task.id, default_checklist_kind(status_key)
                )
                # FNR-21 FR-6.2/6.3: watermark-монитор и капсула миграции контекста
                if run_id:
                    req.usage_snapshot = self._usage_snapshot_factory(task, run_id)
                req.save_handoff = self._save_handoff_factory(task, agent_id)
                # ПСИ регистрирует ИИ (решение владельца 22.12): без HTTP на :8000
                req.register_psi = self._register_psi_factory(task, agent_id)
                req.validate_report = validate_report_factory(
                    self._maker, task.id, agent_id, status_key
                )
                # канал доставки команды остановки (СТ §4.3.2, AH-287): хук
                # остановки крепится раннером только при непустом колбэке опроса
                if run_id:
                    req.stop_requested = self._stop_requested_factory(run_id)
                    req.stop_facts = self._stop_facts_factory(task, run_id, worktree)
                    # FNR-21 FR-6.2: красный порог watermark — штатный стоп-кран
                    req.request_stop = self._request_stop_factory(run_id)
        except Exception as err:  # noqa: BLE001 — демон не должен падать
            log.exception("prep failed: %s — %r", task_code, err)
            log.exception("run failed: %s", task_code)
            from domain.model.validators import DomainError
            from infrastructure.git.worktree import GitError
            from usecase.task.transition import apply_blocked

            # Детерминированный сбой окружения (git/шифрование/дефект кода):
            # ретрай бессмыслен — агенты даже не начинали, а каждый повтор
            # читает кэш-префикс и жжёт токены (шторм 29.10: 306 прогонов на
            # один git-сбой, 87% всех прогонов эры — failed). Инфра-сбой →
            # сразу blocked «требуется участие человека» с причиной-stderr;
            # попытки не сжигаются. Агентские сбои (таймауты, отчёты failed)
            # остаются на ретрай-лестнице.
            infra = isinstance(
                err, (GitError, DomainError, NameError, ImportError, FileNotFoundError)
            )
            try:
                async with self._maker() as s2:
                    task_id = await task_id_by_code(s2, task_code)
                    if infra:
                        try:
                            task_row = await s2.get(Task, task_id)
                            await apply_blocked(
                                s2,
                                task_row,
                                None,
                                str(err)[:500],
                                subject_kind="auto",
                                rule_code="INFRA",
                            )
                        except Exception:  # noqa: BLE001 — blocked любой ценой
                            log.warning("apply_blocked failed for %s", task_code, exc_info=True)
                            await s2.rollback()
                            await s2.execute(
                                sa.text(
                                    "UPDATE task SET status_key = 'blocked', blocked_reason = :r "
                                    "WHERE id = :i"
                                ),
                                {"r": str(err)[:500], "i": str(task_id)},
                            )
                    else:
                        await s2.execute(
                            sa.text(
                                "UPDATE task SET retry_count = retry_count + 1 WHERE code = :c"
                            ),
                            {"c": task_code},
                        )
                    await s2.commit()
                    await release_reservation(
                        s2,
                        task_id,
                        run_id,
                        "failed",
                        str(err)[:500],
                        reason_code="runner_error" if not infra else "infra",
                    )
            finally:
                # слот max_parallel и учёт прогона освобождаются ЛЮБЫМ исходом:
                # сбой БД внутри except-пути раньше оставлял слот навсегда, а
                # _touch_active продолжал поддерживать пульс мёртвого run —
                # свип его никогда не забирал (анализ 11.11.2026)
                self._active.pop(run_id, None)
                self._runs.pop(run_id, None)
            return

        # Прогон агента и применение отчёта — БЕЗ открытых транзакций, пока
        # агент работает: долгая idle-in-transaction замораживала тики демона
        try:
            report = await self.runner.run(req)
            await log_buf.flush()
            # внешние оракулы (0021): проверки проекта, доказательства, неизвестности,
            # стагнация — до применения отчёта, чтобы гейты видели их в том же решении
            await self._after_run(task, agent, report, run_id, run_cwd, status_key, cfg)
            from daemon.runner.circuit import record_failure, record_success

            if run_id:
                from repository.models import TaskRunLog

                async with self._maker() as sf:
                    sf.add(
                        TaskRunLog(
                            run_id=run_id,
                            seq=10**6,
                            kind="system",
                            text=f"прогон завершён: {report.status}",
                        )
                    )
                    await sf.commit()
            # СТ FNR_17 §4.3.3: прогон остановлен по запросу остановки (4.3.1
            # ставит stop_requested_at) — приём документа передачи и закрытие
            # прогона вместо обычного применения отчёта. Точка — после оракулов
            # (_after_run) и ДО circuit-breaker: остановка по запросу не сбой
            # провайдера и не успех; статус задачи и попытки не меняются
            if await self._accept_stopped_run(task, agent, report, cfg, run_id, run_cwd):
                return
            # AH-380: комментарии отчёта вставляет канон-блок _apply_report_txn
            # (единая транзакция отчёта) — здесь дубль вставки убран: каждый
            # комментарий задваивался (блок 26.10 против канона 16.12).
            if not report.comments and report.outcome_code in HANDOFF_OUTCOMES:
                # агент не отписался (обрыв/таймаут/битый отчёт) — след сессии
                # пишет демон от имени агента (решение владельца 04.11.2026)
                from daemon.scheduler.helpers import (
                    _HANDOFF_HEADLINES,
                    write_handoff_comment,
                )

                await write_handoff_comment(
                    self._maker,
                    task.id,
                    agent.id,
                    run_id,
                    _HANDOFF_HEADLINES.get(report.outcome_code, "Сессия завершилась без отчёта"),
                )
            async with self._maker() as session:
                conn_id = (
                    await session.execute(
                        sa.text("SELECT connection_id FROM agent_profile WHERE user_id = :u"),
                        {"u": str(agent_id)},
                    )
                ).scalar_one_or_none()
                if report.status == "success":
                    await record_success(session, conn_id)
                elif report.status == "failed":
                    await record_failure(session, conn_id)
                    from daemon.runner.circuit import maybe_trip

                    await maybe_trip(session, conn_id)
                await self._apply_report(session, task, agent, report, cfg, run_id)
        except Exception as err:  # noqa: BLE001 — демон не должен падать
            log.exception("run failed: %s", task_code)
            from daemon.questions import close_open_questions
            from daemon.scheduler.helpers import write_handoff_comment

            async with self._maker() as s2:
                await close_open_questions(s2, run_id)
                # провайдер недоступен (DNS/сеть/API) — вина среды, не агента:
                # попытку не сжигаем (ФТ-ah-35 «задачи ждут, не блокируются»),
                # отказ пишем в предохранитель — пауза защитит весь конвейер
                provider_down = is_provider_unreachable(str(err))
                if not provider_down:
                    # обычные инфра-сбои считаются попыткой: иначе задача
                    # ретраится вечно (VITRINA-32…35: git-ошибка, ретрай каждый тик)
                    await s2.execute(
                        sa.text("UPDATE task SET retry_count = retry_count + 1 WHERE code = :c"),
                        {"c": task_code},
                    )
                    await s2.commit()
                # сбой среди сессии: лог непуст — след сессии пишет демон.
                # Передаётся ФАБРИКА сессий, не сессия: write_handoff_comment
                # сам открывает соединение (дефект 04.11: передача s2 валила
                # except-путь TypeError'ом — release и предохранитель не
                # выполнялись, попытку дожигал свип)
                task_id = await task_id_by_code(s2, task_code)
                await write_handoff_comment(
                    self._maker,
                    task_id,
                    agent_id,
                    run_id,
                    f"Сбой раннера: {str(err)[:120]}",
                )
                await release_reservation(
                    s2,
                    task_id,
                    run_id,
                    "failed",
                    str(err)[:500],
                    reason_code="provider_unreachable" if provider_down else "runner_error",
                )
                if provider_down:
                    from daemon.runner.circuit import maybe_trip, record_failure

                    # ключ предохранителя — конкретное подключение агента
                    # (None → «default»); раньше писался только default
                    conn_id = (
                        await s2.execute(
                            sa.text("SELECT connection_id FROM agent_profile WHERE user_id = :u"),
                            {"u": str(agent_id)},
                        )
                    ).scalar_one_or_none()
                    await record_failure(s2, conn_id)
                    await maybe_trip(s2, conn_id)
        finally:
            try:
                await log_buf.flush()
            except Exception:  # noqa: BLE001 — сброс буфера не должен ломать cleanup
                pass
            self._active.pop(run_id, None)
            self._runs.pop(run_id, None)
            if hasattr(self, "_stop_requested_runs"):
                self._stop_requested_runs.discard(str(run_id))
            # СТ FNR_17 §4.3.1.2 п.9 (AH-286): время фактической остановки —
            # момент РЕАЛЬНОГО выхода сопрограммы. Best-effort отметка:
            # основной путь закрытия остановленного прогона — _accept_stopped_run
            # (AH-288), finally покрывает остаточные выходы (stale-гвард,
            # сбой приёма) и самозакрытие агента в окне срока ожидания
            await self._mark_stopped_at(run_id)

    # --- фабрики канала остановки (СТ §4.3.2, AH-287) ---

    def _request_stop_factory(self, run_id: str):
        """request_stop() для watermark-хука (FNR-21 FR-6.2 красный порог):
        ставит stop_requested_at — прогон гасит штатный механизм остановки
        (_force_stops → приёмка с запасной капсулой), задача НЕ блокируется.
        Инцидент 21–22.12: deny-петля миграции множила расход (каждый отказ —
        полное перечитывание контекста), кран резал задачи на 20M. Idempotent:
        повторный вызов не перетирает чужую отметку остановки."""

        async def request_stop() -> None:
            async with self._maker() as s:
                await s.execute(
                    sa.text(
                        "UPDATE task_run SET stop_requested_at = now() "
                        "WHERE id = :r AND stop_requested_at IS NULL"
                    ),
                    {"r": str(run_id)},
                )
                await s.commit()

        return request_stop

    def _stop_requested_factory(self, run_id: str):
        """stop_requested() для раннера (СТ §4.3.2, AH-287 + FNR-21 FR-9.2):
        при прогретом in-memory кэше демона (_stop_cache_ready) проверка идёт за
        O(1) без SELECT на каждый вызов инструмента; кэш обновляется пакетно раз
        в тик и мгновенно при разметке остановок. В прямых тестах без тика —
        фолбэк на SELECT по PK."""
        rid = str(run_id)

        async def stop_requested() -> bool:
            if getattr(self, "_stop_cache_ready", False):
                return rid in getattr(self, "_stop_requested_runs", ())
            async with self._maker() as s:
                flag = (
                    await s.execute(
                        sa.text("SELECT stop_requested_at IS NOT NULL FROM task_run WHERE id = :r"),
                        {"r": rid},
                    )
                ).scalar_one_or_none()
                return bool(flag)

        return stop_requested

    def _stop_facts_factory(self, task, run_id: str, worktree):
        """stop_facts() для раннера: 4 факта инструкции остановки (СТ §4.3.2.2
        п.5) — (a) время прогона; (b) открытые пункты чеклиста; (c) ветка и
        незакоммиченные изменения копии (нет worktree — «прогон идёт в корне
        проекта»); (d) последние действия из лога. Каждый факт в собственном
        try/except (AC-4.3.2.3): сбой одного не срывает доставку команды —
        несобранный факт заменит пометка «не удалось получить»."""

        async def stop_facts() -> dict:
            facts: dict = {}
            try:
                async with self._maker() as s:
                    seconds = (
                        await s.execute(
                            sa.text(
                                "SELECT EXTRACT(EPOCH FROM (now() - started_at)) "
                                "FROM task_run WHERE id = :r"
                            ),
                            {"r": str(run_id)},
                        )
                    ).scalar_one_or_none()
                if seconds is not None:
                    facts["run_elapsed"] = _fmt_elapsed(float(seconds))
            except Exception:  # noqa: BLE001 — факт не собран, хук заменит пометкой
                pass
            try:
                async with self._maker() as s:
                    rows = await s.execute(
                        sa.text(
                            "SELECT c.kind AS ckind, ci.position AS position, "
                            "ci.text AS text, ci.status AS status "
                            "FROM checklist_item ci "
                            "JOIN checklist c ON c.id = ci.checklist_id "
                            "WHERE c.task_id = :t "
                            "AND ci.status NOT IN ('done', 'closed') "
                            "ORDER BY c.kind, ci.position"
                        ),
                        {"t": str(task.id)},
                    )
                facts["open_checklist"] = [
                    f"[{r['ckind']}] №{r['position']}: "
                    f"{(r['text'] or '').strip()[:200]} ({r['status']})"
                    for r in rows.mappings().all()
                ]
            except Exception:  # noqa: BLE001 — факт не собран, хук заменит пометкой
                pass
            try:
                if not worktree:
                    facts["worktree"] = "прогон идёт в корне проекта"
                else:
                    from infrastructure.git.worktree import _git, worktree_is_clean

                    wt = Path(worktree)
                    dirty = not await worktree_is_clean(wt)
                    branch = await _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=wt)
                    facts["worktree"] = f"ветка {branch}, " + (
                        "есть незакоммиченные изменения" if dirty else "рабочая копия чиста"
                    )
            except Exception:  # noqa: BLE001 — факт не собран, хук заменит пометкой
                pass
            try:
                async with self._maker() as s:
                    facts["recent_actions"] = await handoff_lines(s, str(run_id))
            except Exception:  # noqa: BLE001 — факт не собран, хук заменит пометкой
                pass
            return facts

        return stop_facts


def _fmt_elapsed(seconds: float) -> str:
    """«Сколько идёт прогон» человеческим текстом: 1 ч 05 мин / 14 мин / 42 с."""
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return f"{seconds // 3600} ч {(seconds % 3600) // 60:02d} мин"
    if seconds >= 60:
        return f"{seconds // 60} мин"
    return f"{seconds} с"
