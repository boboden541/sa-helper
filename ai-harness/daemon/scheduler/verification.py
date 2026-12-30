"""Внешние оракулы после прогона: программные проверки, проверка доказательств,
реестр неизвестностей, детектор стагнации (миграция 0021).

Вынесено в отдельный миксин (VerificationMixin подключается в Daemon): run.py
вызывает _after_run сразу после раннера и до применения отчёта. Всё, что здесь
записывается, читают гейты движка (usecase/task/gates.py) и контекст агента.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import sqlalchemy as sa
from domain.model.appeal import plural_ru
from repository.models import Project, Task, TaskCheck, User

from daemon.checks import (
    CheckConfigError,
    CheckOutcome,
    config_error_outcome,
    load_checks,
    worktree_fingerprint,
)
from daemon.passport_checks import run_checks_with_passport
from daemon.questions import open_question
from daemon.scheduler.helpers import (
    STALL_EXEMPT_OUTCOMES,
    _chronicle,
)


async def _status_meta(session, task) -> tuple[str | None, bool]:
    """(класс стадии, есть ли у статуса чеклист-гейт) — для выбора проверок."""
    try:
        from domain.flow.behaviors import status_def

        sdef = await status_def(session, task)
        return (sdef.kind if sdef else None), bool(sdef and sdef.checklist_gate)
    except Exception:  # noqa: BLE001 — нет графа: проверки по классам не выбираются
        return None, False


class VerificationMixin:
    async def _task_cwd(self, session, task) -> tuple[str | None, str | None]:
        """(каталог прогона в координатах контейнера, корень репозитория проекта)."""
        from infrastructure.paths import host_to_container, task_repo_root

        project = await session.get(Project, task.project_id)
        if not project or not project.path:
            return None, None
        root = host_to_container(task_repo_root(project.path, task.repo_path))
        return root, root

    async def _task_worktree_cwd(self, session, task, worktree) -> str | None:
        """cwd прогона: worktree задачи, иначе корень репозитория."""
        if worktree:
            return str(worktree)
        root, _ = await self._task_cwd(session, task)
        return root

    async def _run_project_checks(
        self,
        project_root: str | None,
        cwd: str | None,
        status_key: str,
        status_kind: str | None,
        cfg,
        has_gate: bool = False,
        base_branch: str | None = None,
        only_ids: frozenset[str] | None = None,
        task=None,
        kind_ctx=None,
        budget=None,
    ) -> list[CheckOutcome]:
        """Проверки из .harness/checks.json корня проекта, запущенные в cwd прогона.
        Нет файла — пусто (гейт не мешает); файл нечитаем — неизвестность.
        FNR-21 FR-5.1: профиль fast (рабочие статусы) / full (приёмка) и
        дельта ветки для paths-фильтра. only_ids — только эти проверки
        (остальные перенесены из зелёной пачки, FNR-22 4.1.3)."""
        if not project_root or not cwd:
            return []
        try:
            defs = load_checks(Path(project_root))
        except CheckConfigError as err:
            return [config_error_outcome(err)]
        if only_ids is not None:
            defs = [d for d in defs if d.id in only_ids]
        if not defs:
            return []
        timeout = int(cfg.get("daemon.check_timeout_seconds") or 600)
        profile = "fast" if status_kind == "work" else "full"
        att_refs = await self._attachment_refs(task) if task is not None else None
        return await run_checks_with_passport(  # FNR-22 4.2.1 п. 5: без паспорта — неизвестность
            defs,
            project_root,
            Path(cwd),
            status_key,
            status_kind,
            timeout,
            has_gate,
            profile=profile,
            base_branch=base_branch,
            att_refs=att_refs,
            kind_ctx=kind_ctx,
            budget=budget,
        )

    async def _attachment_refs(self, task) -> dict:
        from usecase.attachment.refs import current_attachment_refs  # FNR-22 4.3.1 п.8

        async with self._maker() as s:
            return await current_attachment_refs(s, task)

    async def _record_checks(
        self, session, task_id, run_id, outcomes: list[CheckOutcome], origin: str
    ) -> list[TaskCheck]:
        batch = uuid.uuid4()
        rows = [
            TaskCheck(
                task_id=task_id,
                run_id=run_id,
                batch_id=batch,
                origin=origin,
                check=o.check,
                title=o.title,
                passed=o.passed,
                detail=(o.detail or "")[:4000] or None,
                unknowns=o.unknowns or None,
                claims=o.claims or None,
                duration_ms=o.duration_ms,
                artifacts=o.artifacts,
            )
            for o in outcomes
        ]
        session.add_all(rows)
        return rows

    async def _record_stall(
        self, session, task, fingerprint: str | None, report, outcomes, notes_fp: str | None = None
    ) -> bool:
        """True — прогон не изменил ничего (стагнация). Работа — код, чеклист,
        связи, переход: счёт изыскания с нуля. Изыскание — заметки досье или
        отчёт без работы: не застой, но notes_streak растёт (research.py)."""
        # обрывы среды/плановые смены сессии не считаются «без изменений»:
        # сессию убили (таймаут, свип по heartbeat, лимит ходов) — агент не
        # успел показать прогресс; раньше два таких обрыва блокировали
        # тестировщика «2 прогона без изменений» (AH-287/AH-296, 11.12.2026)
        if (report.outcome_code or "") in STALL_EXEMPT_OUTCOMES:
            return False
        work_changed = bool(
            report.checklist_updates
            or report.relations_updates
            or (report.status == "success" and report.proposed_transition)
        )
        code_changed = bool(fingerprint) and fingerprint != (task.progress_fingerprint or "")
        notes_changed = bool(notes_fp) and notes_fp != (task.notes_fingerprint or "")
        if fingerprint:
            task.progress_fingerprint = fingerprint
        if notes_fp:
            task.notes_fingerprint = notes_fp
        if work_changed or code_changed:
            task.stall_count = 0
            task.notes_streak = 0
            return False
        if notes_changed or report.artifact_md:
            task.stall_count = 0
            task.notes_streak = (task.notes_streak or 0) + 1
            return False
        task.stall_count = (task.stall_count or 0) + 1
        return True

    async def _maybe_block_stalled(self, session, task, cfg, commit: bool = False) -> bool:
        """N прогонов подряд без изменений или затянувшееся изыскание — блокировка
        «нет прогресса»."""
        from daemon.scheduler.research import notes_limits, research_block_reason

        limit = max(1, int(cfg.get("daemon.stall_runs") or 2))
        _directive, research_limit = notes_limits(cfg)
        options_key = "NO_PROGRESS"
        if research_limit and (task.notes_streak or 0) >= research_limit:
            reason = research_block_reason(task.notes_streak)
            options_key = "RESEARCH"
        elif (task.stall_count or 0) >= limit:
            runs = plural_ru(task.stall_count, "прогон", "прогона", "прогонов")
            reason = (
                f"Агент застрял: {runs} подряд он не изменил ничего — ни кода, ни чеклиста, "
                "ни заметок, ни отчёта. Посмотрите ленту прогонов: если агент упирается в "
                "неясную постановку — уточните её; если сбоит среда или модель — устраните "
                "и верните задачу в работу."
            )
        else:
            return False
        from usecase.task.transition import apply_blocked

        await apply_blocked(
            session,
            task,
            None,
            reason,
            subject_kind="auto",
            rule_code="NO_PROGRESS",
            commit=commit,
            options_key=options_key,
        )
        return True

    async def _maybe_check_crank(self, session, task, outcomes, cfg) -> None:
        """Стоп-кран красных пачек (СТ FNR-19 4.1.3): N пачек подряд с явным
        провалом — блокировка CHECK_FAIL с перечнем упавших проверок и
        уведомление владельцу. Провал = код выхода ≠ 0; пачка из одних
        неизвестностей счётчик не двигает (среда — не провал кода), зелёная
        пачка обнуляет. Снятие блокировки человеком обнуляет счёт (transition)."""
        all_green = all(o.passed and not o.unknowns for o in outcomes)
        if all_green:
            task.check_fail_streak = 0
            return
        explicit = [o.title for o in outcomes if not o.passed and not o.unknowns]
        if not explicit:
            return
        task.check_fail_streak = (task.check_fail_streak or 0) + 1
        limit_raw = str(cfg.get("daemon.check_fail_limit") or "3").strip().lower()
        if limit_raw in ("0", "off"):
            return
        try:
            limit = max(1, int(limit_raw))
        except ValueError:
            limit = 3
        if (task.check_fail_streak or 0) < limit:
            return
        from usecase.journal.notifications import raise_event
        from usecase.task.transition import apply_blocked

        names = ", ".join(explicit[:5])
        times = plural_ru(task.check_fail_streak or 0, "раз", "раза", "раз")
        await apply_blocked(
            session,
            task,
            None,
            f"Автоматические проверки не пройдены {times} подряд: {names}. Чтобы не "
            "тратить прогоны впустую, конвейер остановил задачу. Посмотрите блок «Проверки» "
            "на карточке: ошибка в работе задачи — верните её в работу с комментарием; "
            "неверна сама проверка — исправьте проверку. Возврат обнуляет счёт.",
            subject_kind="auto",
            rule_code="CHECK_FAIL",
            commit=False,
        )
        await raise_event(
            session,
            task.code,
            "check_fail_limit",
            f"{task.code}: проверки не пройдены {times} подряд ({names}) — нужен человек",
            tech_detail="; ".join(explicit)[:500],
        )

    async def _mint_checks_stamp_if_green(self, session, task, cwd, outcomes) -> None:
        """Зелёная пачка демона — печать «checks»: фиксирует дельту ветки для
        пере-использования (СТ FNR-19 4.2.1). Нет worktree/git — печати нет,
        пере-использование не включается (безопасный дефолт — полный перегон)."""
        if not cwd or not outcomes:
            return
        if not all(o.passed and not o.unknowns for o in outcomes):
            return
        from usecase.task.verify_stamp import checks_stamp_fingerprint, mint_checks_stamp

        parts = await checks_stamp_fingerprint(Path(cwd))
        if parts is None:
            return
        await mint_checks_stamp(session, task, parts[0], parts[1])

    async def _checks_reusable(
        self,
        task,
        project_root,
        cwd,
        stamp,
        status_key,
        status_kind,
        has_gate,
        cfg,
        base_branch: str | None = None,
    ):
        """План пере-использования зелёной пачки по проверкам (СТ FNR-19 4.2.1,
        FNR-22 4.1.3): None — полный перегон; иначе какие проверки переносятся,
        а какие (области e2e/visual/story) исполняются заново."""
        from daemon.scheduler.check_reuse import reuse_plan

        return await reuse_plan(
            self._maker,
            task,
            project_root,
            cwd,
            stamp,
            status_key,
            status_kind,
            has_gate,
            cfg,
            base_branch=base_branch,
        )

    async def _after_run(
        self, task, agent, report, run_id, cwd: str | None, status_key: str, cfg
    ) -> None:
        """После раннера, до применения отчёта: проверки (с пере-использованием
        зелёной пачки 4.2.1 и стоп-краном красных 4.1.3) → доказательства →
        неизвестности → стагнация. Короткая сессия, один коммит; сбой любой
        части пишется в хронику и не роняет применение отчёта."""
        maker = self._maker
        try:
            async with maker() as s:
                project_root, _ = await self._task_cwd(s, task)
                kind, has_gate = await _status_meta(s, task)
                # скоуп проверок — дельта от родителя (ветка истории или база),
                # иначе задача истории «видела» в своей дельте работу соседей
                from usecase.task.git_refs import task_git_refs

                refs = await task_git_refs(s, task)
                base_branch = refs.parent if refs else "main"
                from usecase.task.verify_stamp import CHECKS_STAMP_KIND, active_stamp

                stamp = await active_stamp(s, task.id, CHECKS_STAMP_KIND)
                from daemon.visual.runner import visual_context

                vctx = await visual_context(s, task, project_root)
            outcomes: list[CheckOutcome] = []
            plan = None
            if stamp is not None and project_root and cwd:
                plan = await self._checks_reusable(
                    task,
                    project_root,
                    cwd,
                    stamp,
                    status_key,
                    kind,
                    has_gate,
                    cfg,
                    base_branch=base_branch,
                )
            reused = plan is not None and not plan.rerun
            if not reused:
                outcomes = await self._run_project_checks(
                    project_root,
                    cwd,
                    status_key,
                    kind,
                    cfg,
                    has_gate,
                    base_branch=base_branch,
                    only_ids=plan.rerun if plan is not None else None,
                    task=task,
                    kind_ctx=vctx,
                )
            if plan is not None and plan.rerun and plan.reuse:
                from daemon.scheduler.check_reuse import carried_outcomes

                async with maker() as s:
                    outcomes = await carried_outcomes(s, task.id, plan.reuse) + outcomes
            from daemon.scheduler.acceptance_checks import add_story_acceptance  # FNR-22 4.2.4

            outcomes, reused = await add_story_acceptance(
                maker, task, cwd, status_key, kind, has_gate, cfg, outcomes, plan, reused
            )
            if not reused:  # FNR-22 4.3.3: дизайн-ревью по свежим визуальным сверкам
                from daemon.scheduler.design_review import run_design_reviews

                outcomes = outcomes + await run_design_reviews(
                    self, task, outcomes, project_root, cfg
                )
            fp = await worktree_fingerprint(Path(cwd) if cwd else None)
            from daemon.scheduler.research import dossier_fingerprint

            notes_fp = await dossier_fingerprint(project_root, task)
            async with maker() as s:
                fresh = (
                    await s.execute(sa.select(type(task)).where(type(task).id == task.id))
                ).scalar_one()
                # статус ушёл во время прогона: проверки и claims чужого статуса
                # не пишем — «последняя пачка» гейтит переход на новом статусе
                # и заблокировала бы чужую работу; неизвестности пишем всегда
                # (знание о пробелах постановки не привязано к статусу)
                status_left = fresh.status_key != status_key
                if not status_left:
                    if reused:
                        s.add(
                            _chronicle(
                                fresh.id,
                                "agent",
                                "Проверки: продуктовая дельта с зелёной пачки не менялась "
                                "— пере-использованы без перегона (FNR-19 4.2.1)",
                            )
                        )
                    else:
                        await self._record_checks(s, fresh.id, run_id, outcomes, origin="daemon")
                        if outcomes:
                            passed_n = sum(1 for o in outcomes if o.passed and not o.unknowns)
                            failed = [
                                o.title for o in outcomes if not (o.passed and not o.unknowns)
                            ]
                            if failed:
                                session_msg = (
                                    f"Проверки: пройдено {passed_n}/{len(outcomes)}; не пройдено: "
                                    + ", ".join(failed[:6])
                                )
                            else:
                                session_msg = f"Проверки: пройдено {len(outcomes)}/{len(outcomes)}"
                            s.add(_chronicle(fresh.id, "agent", session_msg))
                        await self._maybe_check_crank(s, fresh, outcomes, cfg)
                        await self._mint_checks_stamp_if_green(s, fresh, cwd, outcomes)
                    await self._record_claims(s, fresh, run_id, report, cwd, stage_kind=kind)
                await self._record_unknowns(s, fresh, run_id, report)
                if not status_left:
                    await self._record_stall(s, fresh, fp, report, outcomes, notes_fp)
                from daemon.scheduler.file_scope import note_zone_hits  # FNR-22 4.6.4

                await note_zone_hits(s, fresh)
                await s.commit()
        except Exception:  # noqa: BLE001 — оракулы не должны ронять отчёт
            import logging

            logging.getLogger("daemon").warning(
                "оракулы после прогона не записаны: %s", task.code, exc_info=True
            )

    # --- фабрики инструментов прогона (ask_person / harness_check / create_tasks / политика) ---

    def _register_psi_factory(self, task, agent_id):
        """register_psi(sections, preamble_md) для раннера (решение владельца
        22.12 «ПСИ регистрирует ИИ»): доверенная доменная регистрация версии
        (psi_uc.create_version) мимо защищённых портов — HTTP-путь агентам
        запрещён политикой (щит FNR-18, инцидент AH-374: 6 отказов на curl).
        Только для историй — иначе ValueError агенту."""

        async def register_psi(sections, preamble_md=None) -> dict:
            from usecase.story.psi import create_version, get_document
            from usecase.story.reference import is_story

            async with self._maker() as s:
                fresh = await s.get(Task, task.id)
                if fresh is None or not await is_story(s, fresh):
                    raise ValueError("register_psi — только у истории (тип story)")
                # дубль-гард (инцидент AH-374: v3 — техдубль v2, целый круг
                # составление+регистрация+ревизия сгорел впустую)
                try:
                    doc = await get_document(s, fresh.code)
                    if doc is not None:

                        def _sig(sections_):
                            return [
                                (
                                    str(i.get("action", "")).strip(),
                                    str(i.get("expected", "")).strip(),
                                    str(i.get("taskCode") or "").strip(),
                                )
                                for sec in sections_
                                for i in sec.get("items", [])
                            ]

                        def _doc_sig(doc_):
                            return [
                                (
                                    str(i.get("text", "")).strip(),
                                    str(i.get("expected", "")).strip(),
                                    "",
                                )
                                for i in doc_.get("items", [])
                                if i.get("kind") == "item"
                            ]

                        if _sig(sections) == _doc_sig(doc):
                            raise ValueError(
                                "payload идентичен последней зарегистрированной версии — "
                                "регистрация не нужна; внеси исправления по находкам ревизии"
                            )
                except ValueError:
                    raise
                except Exception:  # noqa: BLE001 — сбой сверки не блокирует регистрацию
                    pass
                agent = await s.get(User, agent_id)
                version = await create_version(
                    s, fresh.code, agent, sections, preamble_md=preamble_md
                )
                await s.commit()
            return {"ok": True, "version": version}

        return register_psi

    def _ask_person_factory(self, task, agent_id, run_id, cfg):
        """ask_person(question, choices) для раннера: вопрос на карточку БЕЗ
        ожидания (решение владельца 22.12 «не звать и не ждать» — инструмент
        сразу отвечает «продолжай по рекомендованному сценарию», ответ человека
        доезжает до следующей сессии через контекст задачи). Прогон не стоит в
        ожидании и не сгорает в нём (инцидент AH-374: сессии умирали в
        timeout_work, ожидая ответа на вопрос)."""
        wait = float(cfg.get("daemon.question_wait_minutes") or 15)

        async def ask_person(question: str, choices: list[str] | None = None) -> dict:
            return await open_question(
                self._maker,
                task_id=task.id,
                run_id=run_id,
                agent_id=agent_id,
                question=question,
                choices=choices,
                wait_minutes=wait,
                task_code=task.code,
                blocking=False,
            )

        return ask_person

    def _command_ask_factory(self, task, agent_id, run_id, cfg):
        """command_ask(command) для хука политики: согласие на рискованную команду."""
        wait = float(cfg.get("daemon.question_wait_minutes") or 15)

        async def command_ask(command: str) -> dict:
            res = await open_question(
                self._maker,
                task_id=task.id,
                run_id=run_id,
                agent_id=agent_id,
                question=f"Агент запрашивает разрешение выполнить команду:\n{command[:1500]}",
                choices=["Разрешить", "Разрешить всегда (эта команда)", "Запретить"],
                wait_minutes=wait,
                kind="command",
                task_code=task.code,
            )
            if res.get("answered") and res.get("answer"):
                from domain.verification.command_policy import consent_verdict

                allow, always = consent_verdict(str(res["answer"]))
                if allow and always:
                    await self._remember_command(task, command)
                return {"allow": allow, "always": always, "answer": res["answer"]}
            return {"allow": False, "always": False, "answer": res.get("answer")}

        return command_ask

    async def _remember_command(self, task, command: str) -> None:
        from usecase.settings.command_policy import remember_command

        async with self._maker() as s:
            await remember_command(s, task.project_id, command)
            await s.commit()

    def _resource_register_factory(self, task, run_id):
        """resource_register(kind, ref, note) для раннера (FNR_18 4.2.2): запись
        реестра ресурсов проб qa_resource. Колбэк открывает свою сессию; задача
        и прогон подставляются из контекста прогона. Пара «тип + ссылка»
        уникальна: повторная регистрация обновляет note/прогон (updated=true).
        Вне прогона (run_id нет) — отказ: реестр без прогона не осмыслен."""

        async def resource_register(kind: str, ref: str, note: str | None) -> dict:
            from repository.models import QaResource

            if run_id is None:
                raise ValueError("регистрация ресурса доступна только в прогоне")
            async with self._maker() as s:
                existing = (
                    await s.execute(
                        sa.select(QaResource).where(QaResource.kind == kind, QaResource.ref == ref)
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    existing.note = note
                    existing.run_id = run_id
                    existing.task_id = task.id
                    await s.commit()
                    return {"ok": True, "id": str(existing.id), "updated": True}
                row = QaResource(
                    task_id=task.id,
                    run_id=run_id,
                    kind=kind,
                    ref=ref,
                    note=note,
                )
                s.add(row)
                await s.commit()
                return {"ok": True, "id": str(row.id), "updated": False}

        return resource_register

    async def _allowed_commands(self, session, project_id) -> list[str]:
        from usecase.settings.command_policy import allowed_commands

        return await allowed_commands(session, project_id)

    def _self_check_factory(
        self,
        task,
        run_id,
        project_root: str | None,
        cwd: str | None,
        status_key: str,
        status_kind: str | None,
        cfg,
        has_gate: bool = False,
        base_branch: str | None = None,
    ):
        """harness_check() для раннера: те же проверки, что у демона, с записью
        результата (origin=agent) — агент исправляет до отчёта. Вызов держит
        бюджет daemon.self_check_budget_seconds: долгое исполняет демон после
        прогона, вне сессии (иначе сессия ждала часами и обрывалась)."""
        maker = self._maker

        async def self_check() -> dict:
            from daemon.checks import CheckBudget
            from daemon.visual.runner import visual_context

            budget = CheckBudget(int(cfg.get("daemon.self_check_budget_seconds") or 420))
            async with maker() as s:
                vctx = await visual_context(s, task, project_root)
            outcomes = await self._run_project_checks(
                project_root,
                cwd,
                status_key,
                status_kind,
                cfg,
                has_gate,
                base_branch=base_branch,
                task=task,
                kind_ctx=vctx,
                budget=budget,
            )
            from daemon.scheduler.acceptance_checks import story_acceptance_outcomes

            outcomes += await story_acceptance_outcomes(
                maker, task, cwd, status_key, status_kind, has_gate, cfg, force=True, budget=budget
            )
            async with maker() as s:
                rows = await self._record_checks(s, task.id, run_id, outcomes, origin="agent")
                await s.commit()
            return _checks_payload(outcomes, rows[0].batch_id if rows else None, budget)

        return self_check

    async def _command_policy_for(self, session, task, cfg) -> dict:
        from infrastructure.stand import settings_trusted_hosts, stand_path, stand_trusted_hosts

        from daemon.command_policy import policy_from_settings

        hosts: set[str] = set()
        project = await session.get(Project, task.project_id)
        if project is not None and project.path:
            # адреса, которые конвейер сам вручил агенту (манифест стенда):
            # только внутренние с портом — публичные только через настройку
            hosts |= stand_trusted_hosts(stand_path(project.path, task.repo_path))
        hosts |= settings_trusted_hosts(cfg.get("daemon.command_trusted_hosts"))
        effective_cfg = cfg
        proj_mode = getattr(project, "command_policy_mode", None) if project is not None else None
        if proj_mode:
            effective_cfg = {**cfg, "daemon.command_policy": proj_mode}
        zones: list[str] = []
        if project is not None and project.path:
            from infrastructure.paths import host_to_container

            root = host_to_container(project.path).rstrip("/")
            zones += [
                f"{root}/.harness/plans/{task.code}",
                f"{root}/.harness/worktrees/{task.code}",
            ]
        return policy_from_settings(
            effective_cfg,
            await self._allowed_commands(session, task.project_id),
            trusted_hosts=hosts,
            task_code=task.code,
            own_zones=tuple(zones),
        )


DEFERRED_NOTE = (
    "Отложенные проверки не уложились в бюджет сессии — их исполнит демон пачкой "
    "после твоего отчёта; красная пачка демона вернёт задачу с перечнем. "
    "harness_check ради них повторно не вызывай — сдавай отчёт submit_report."
)


def _checks_payload(outcomes: list[CheckOutcome], batch_id=None, budget=None) -> dict:
    """Ответ harness_check агенту: машинный JSON + короткая сводка; batch —
    ссылка на пачку для доказательств (FNR-22 4.1.5: check:<пачка>[/<id>]);
    deferred — проверки, отложенные демону бюджетом сессии."""
    from domain.verification.cases import failed_case_lines

    deferred = list(budget.deferred) if budget is not None else []
    failed = [o for o in outcomes if not (o.passed and not o.unknowns)]
    cases = {o.check: failed_case_lines(o.artifacts) for o in outcomes}
    lines = []
    for o in outcomes:
        mark = "✅" if (o.passed and not o.unknowns) else "❌"
        lines.append(f"{mark} {o.title}")
        if o.unknowns:
            lines.append(f"   неизвестно: {'; '.join(o.unknowns)[:300]}")
        if cases[o.check]:
            lines += [f"   {c}" for c in cases[o.check]]
        elif not o.passed and o.detail:
            lines.append(
                "   " + o.detail.strip().splitlines()[-1][:200] if o.detail.strip() else ""
            )
    for d in deferred:
        lines.append(f"⏭ {d['title']} — отложена демону ({d['reason']})")
    summary = (
        f"Проверки: пройдено {len(outcomes) - len(failed)}/{len(outcomes)}"
        if outcomes
        else (
            "Проверки в сессии не запускались"
            if deferred
            else "Проверки не настроены (.harness/checks.json)"
        )
    )
    if deferred:
        summary += f"; отложено демону: {len(deferred)}"

    return {
        "checks": [
            {
                "id": o.check,
                "title": o.title,
                "passed": o.passed and not o.unknowns,
                "unknowns": o.unknowns,
                "detail": (o.detail or "")[-600:],
                "failed_cases": cases[o.check],
            }
            for o in outcomes
        ],
        "passed": not failed,
        "summary": summary,
        "report": "\n".join(line for line in lines if line.strip()),
        "batch": f"check:{str(batch_id)[:8]}" if batch_id else None,
        "deferred": deferred,
        "note": DEFERRED_NOTE if deferred else None,
    }
