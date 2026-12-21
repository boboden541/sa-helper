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
from domain.verification.citations import (
    STATUS_MISMATCH,
    STATUS_UNVERIFIED,
    STATUS_VERIFIED,
    verify_claims,
)
from repository.models import Project, Task, TaskCheck, TaskClaim, Unknown, User

from daemon.checks import (
    CheckConfigError,
    CheckOutcome,
    changed_files,
    config_error_outcome,
    load_checks,
    run_checks,
    select_checks,
    worktree_fingerprint,
)
from daemon.questions import open_question
from daemon.scheduler.helpers import (
    STALL_EXEMPT_OUTCOMES,
    _chronicle,
    active_child_titles,
    fit_child_title,
    norm_task_title,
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
        from repository.models import Project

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
    ) -> list[CheckOutcome]:
        """Проверки из .harness/checks.json корня проекта, запущенные в cwd прогона.
        Нет файла — пусто (гейт не мешает); файл нечитаем — неизвестность.
        FNR-21 FR-5.1: профиль fast (рабочие статусы) / full (приёмка) и
        дельта ветки для paths-фильтра."""
        if not project_root or not cwd:
            return []
        try:
            defs = load_checks(Path(project_root))
        except CheckConfigError as err:
            return [config_error_outcome(err)]
        if not defs:
            return []
        timeout = int(cfg.get("daemon.check_timeout_seconds") or 600)
        profile = "fast" if status_kind == "work" else "full"
        return await run_checks(
            defs,
            Path(cwd),
            status_key,
            status_kind,
            timeout,
            has_gate,
            profile=profile,
            base_branch=base_branch,
        )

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
            )
            for o in outcomes
        ]
        session.add_all(rows)
        return rows

    async def _record_claims(self, session, task, run_id, report, cwd: str | None) -> dict:
        """Проверка доказательств отчёта программой (резолвер file:line)."""
        if not report.claims:
            return {}
        verifications = verify_claims(report.claims, Path(cwd)) if cwd else []
        counts = {STATUS_VERIFIED: 0, STATUS_MISMATCH: 0, STATUS_UNVERIFIED: 0}
        if not verifications and report.claims:
            # каталога нет — проверить нельзя; честно: непроверено
            for raw in report.claims:
                counts[STATUS_UNVERIFIED] += 1
                session.add(
                    TaskClaim(
                        task_id=task.id,
                        run_id=run_id,
                        text=str(raw.get("text") or "")[:2000],
                        confidence=str(raw.get("confidence") or "inferred"),
                        evidence=raw.get("evidence") or [],
                        verification=[],
                        status=STATUS_UNVERIFIED,
                    )
                )
        for v in verifications:
            counts[v.status] += 1
            session.add(
                TaskClaim(
                    task_id=task.id,
                    run_id=run_id,
                    text=v.text,
                    confidence=v.confidence,
                    evidence=list(v.evidence),
                    verification=[{"ref": c.ref, "ok": c.ok, "detail": c.detail} for c in v.checks],
                    status=v.status,
                )
            )
        if counts[STATUS_MISMATCH]:
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Доказательства: {counts[STATUS_MISMATCH]} утверждений с битыми ссылками "
                    f"(подтверждено {counts[STATUS_VERIFIED]}, без ссылок "
                    f"{counts[STATUS_UNVERIFIED]}) — переход вперёд заблокирован",
                )
            )
        elif counts[STATUS_VERIFIED]:
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Доказательства подтверждены программой: {counts[STATUS_VERIFIED]} "
                    "утверждений",
                )
            )
        return counts

    async def _record_unknowns(self, session, task, run_id, report) -> int:
        """Реестр неизвестностей: upsert по нормализованному тексту вопроса."""
        if not report.unknowns:
            return 0
        changed = 0
        items = report.unknowns
        if any(not isinstance(i, dict) or "question_hash" not in i for i in items):
            # отчёт собран вручную (тест/легаси-раннер): нормализуем как контракт
            from domain.verification.citations import parse_unknowns

            items = parse_unknowns(items)
        for item in items:
            item_hash = item.get("question_hash") or ""
            if not item_hash and item.get("id"):
                if item.get("status") != "resolved":
                    continue  # id без закрытия — нечего применять
                # закрытие по короткому id (U-xxxxxxxx из контекста/отказа):
                # агент не мог воспроизвести полный текст записи для хэша
                # закрытие по короткому id (U-xxxxxxxx из контекста/отказа):
                # агент не мог воспроизвести полный текст записи для хэша
                prefix = str(item["id"]).removeprefix("U-")
                matches = (
                    (
                        await session.execute(
                            sa.select(Unknown)
                            .where(
                                Unknown.task_id == task.id,
                                Unknown.question_hash.like(prefix + "%"),
                            )
                            .limit(2)
                        )
                    )
                    .scalars()
                    .all()
                )
                if len(matches) == 1:
                    item = {**item, "question_hash": matches[0].question_hash}
                    item_hash = matches[0].question_hash
                else:
                    session.add(
                        _chronicle(
                            task.id,
                            "agent",
                            f"Неизвестность {item['id']}: "
                            + (
                                "id неоднозначен — закрой полным текстом"
                                if matches
                                else "id не найден"
                            ),
                        )
                    )
                    continue
            existing = (
                await session.execute(
                    sa.select(Unknown).where(
                        Unknown.task_id == task.id, Unknown.question_hash == item_hash
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    Unknown(
                        task_id=task.id,
                        run_id=run_id,
                        question=item["question"],
                        question_hash=item["question_hash"],
                        severity=item["severity"],
                        status=item["status"],
                        probes=item["probes"],
                        evidence_for=item["evidence_for"],
                        evidence_against=item["evidence_against"],
                        resolution=item["resolution"],
                    )
                )
                changed += 1
            else:
                existing.run_id = run_id
                existing.severity = item["severity"]
                existing.probes = item["probes"]
                existing.evidence_for = item["evidence_for"]
                existing.evidence_against = item["evidence_against"]
                if item["status"] == "resolved" and item["resolution"]:
                    existing.status = "resolved"
                    existing.resolution = item["resolution"]
                    changed += 1
        if changed:
            open_high = (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(Unknown)
                    .where(
                        Unknown.task_id == task.id,
                        Unknown.status != "resolved",
                        Unknown.severity.in_(("high", "critical")),
                    )
                )
            ).scalar_one()
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Неизвестности: {changed} записей обновлено; открытых высокой "
                    f"важности — {open_high} (закрывают done, пока их не снимут)",
                )
            )
        return changed

    async def _record_stall(self, session, task, fingerprint: str | None, report, outcomes) -> bool:
        """True — прогон не изменил ни код, ни состояние задачи (стагнация)."""
        # обрывы среды/плановые смены сессии не считаются «без изменений»:
        # сессию убили (таймаут, свип по heartbeat, лимит ходов) — агент не
        # успел показать прогресс; раньше два таких обрыва блокировали
        # тестировщика «2 прогона без изменений» (AH-287/AH-296, 11.12.2026)
        if (report.outcome_code or "") in STALL_EXEMPT_OUTCOMES:
            return False
        state_changed = bool(
            report.checklist_updates
            or report.artifact_md
            or report.relations_updates
            or (report.status == "success" and report.proposed_transition)
        )
        code_changed = bool(fingerprint) and fingerprint != (task.progress_fingerprint or "")
        if fingerprint:
            task.progress_fingerprint = fingerprint
        if state_changed or code_changed:
            task.stall_count = 0
            return False
        task.stall_count = (task.stall_count or 0) + 1
        return True

    async def _maybe_block_stalled(self, session, task, cfg, commit: bool = False) -> bool:
        """N прогонов подряд без изменений — блокировка «нет прогресса»."""
        limit = max(1, int(cfg.get("daemon.stall_runs") or 2))
        if (task.stall_count or 0) < limit:
            return False
        from usecase.task.transition import apply_blocked

        await apply_blocked(
            session,
            task,
            None,
            "Требуется участие человека: "
            f"{task.stall_count} прогонов подряд без единого изменения — ни кода, ни "
            "чеклиста, ни отчёта. Проверьте постановку и доступность провайдера.",
            subject_kind="auto",
            rule_code="NO_PROGRESS",
            commit=commit,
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
        await apply_blocked(
            session,
            task,
            None,
            f"Стоп-кран проверок: {task.check_fail_streak} красных пачек подряд — "
            f"не проходят: {names}. Разберитесь вручную и снимите блокировку "
            "(снятие обнуляет счёт)",
            subject_kind="auto",
            rule_code="CHECK_FAIL",
            commit=False,
        )
        await raise_event(
            session,
            task.code,
            "check_fail_limit",
            f"{task.code}: стоп-кран проверок — {task.check_fail_streak} красных пачек "
            f"подряд ({names}). Требуется участие человека",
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
    ) -> bool:
        """Пере-использование зелёной пачки (СТ FNR-19 4.2.1): последняя пачка
        (любой origin — её видит и гейт) зелёная, состав проверок совпадает с
        текущим статусом, продуктовая дельта с зачёта не менялась (коммиты —
        по маске печатей с учётом .harness, грязная часть — отпечатком
        worktree). Красная пачка/с неизвестностями — всегда полный перегон."""
        from usecase.task.gates import latest_batch_verdict
        from usecase.task.verify_stamp import (
            _checks_mask,
            checks_stamp_fingerprint,
            product_files_since,
        )

        try:
            defs = load_checks(Path(project_root))
        except CheckConfigError:
            return False
        if not defs:
            return False
        head_part, _, dirty_part = (stamp.head_commit or "").partition(":")
        if not head_part or not dirty_part:
            return False
        timeout = int(cfg.get("daemon.check_timeout_seconds") or 600)
        profile = "fast" if status_kind == "work" else "full"
        changed = (
            await changed_files(Path(cwd), base_branch) if any(d.paths for d in defs) else None
        )
        applicable = {
            d.id
            for d, _t in select_checks(
                defs,
                status_key,
                status_kind,
                timeout,
                has_gate,
                profile=profile,
                changed=changed,
            )
        }
        async with self._maker() as s:
            verdict, batch_ids = await latest_batch_verdict(s, task.id)
            committed = await product_files_since(s, task, head_part, mask=_checks_mask)
        if verdict != "green" or set(batch_ids) != applicable:
            return False
        parts = await checks_stamp_fingerprint(Path(cwd))
        if parts is None or parts[1] != dirty_part:
            return False
        return not committed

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
                base_branch = (
                    await s.execute(
                        sa.text(
                            "SELECT p.base_branch FROM project p "
                            "JOIN task t ON t.project_id = p.id WHERE t.id = :t"
                        ),
                        {"t": str(task.id)},
                    )
                ).scalar_one_or_none() or "main"
                from usecase.task.verify_stamp import CHECKS_STAMP_KIND, active_stamp

                stamp = await active_stamp(s, task.id, CHECKS_STAMP_KIND)
            outcomes: list[CheckOutcome] = []
            reused = False
            if stamp is not None and project_root and cwd:
                reused = await self._checks_reusable(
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
            if not reused:
                outcomes = await self._run_project_checks(
                    project_root,
                    cwd,
                    status_key,
                    kind,
                    cfg,
                    has_gate,
                    base_branch=base_branch,
                )
            fp = await worktree_fingerprint(Path(cwd) if cwd else None)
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
                    await self._record_claims(s, fresh, run_id, report, cwd)
                await self._record_unknowns(s, fresh, run_id, report)
                if not status_left:
                    await self._record_stall(s, fresh, fp, report, outcomes)
                await s.commit()
        except Exception:  # noqa: BLE001 — оракулы не должны ронять отчёт
            import logging

            logging.getLogger("daemon").warning(
                "оракулы после прогона не записаны: %s", task.code, exc_info=True
            )

    # --- фабрики инструментов прогона (ask_person / harness_check / create_tasks / политика) ---

    def _usage_snapshot_factory(self, task, run_id):
        """usage_snapshot() для watermark-хука (FNR-21 FR-6.2): заполненность окна
        последнего хода + токены прогона и задачи (по PK — тот же паттерн, что
        канал остановки; вызывается на каждый инструмент, запрос должен быть
        дешёвым). None-строка — прогон уже закрыт."""

        async def usage_snapshot() -> dict | None:
            async with self._maker() as s:
                row = (
                    await s.execute(
                        sa.text(
                            "SELECT tr.last_context_tokens, "
                            "tr.input_tokens + tr.output_tokens + tr.cache_tokens, "
                            "coalesce((SELECT sum(t2.input_tokens + t2.output_tokens "
                            "+ t2.cache_tokens) FROM task_run t2 "
                            "WHERE t2.task_id = tr.task_id), 0) "
                            "FROM task_run tr WHERE tr.id = :r"
                        ),
                        {"r": str(run_id)},
                    )
                ).first()
            if row is None:
                return None
            return {
                "last_context": int(row[0] or 0),
                "run_tokens": int(row[1] or 0),
                "task_tokens": int(row[2] or 0),
            }

        return usage_snapshot

    def _save_handoff_factory(self, task, agent_id):
        """save_handoff(sections) для раннера (FNR-21 FR-6.3): валидация капсулы
        (лимиты секций, сумма ≤6000 — ValueError агенту) и запись тем же
        сохранителем, что stop-документы: task_artifact kind=handoff v(max+1)
        + файл .harness/handoffs/<код>.md."""

        async def save_handoff(sections: dict) -> dict:
            from daemon.scheduler.handoff import build_capsule_md

            text = build_capsule_md(sections if isinstance(sections, dict) else {})
            async with self._maker() as s:
                fresh = await s.get(Task, task.id)
                if fresh is None:
                    raise ValueError("задача прогона не найдена")
                file_path, ver, _note = await self._save_handoff_document(s, fresh, text, agent_id)
                await s.commit()
            return {
                "ok": True,
                "version": ver,
                "chars": len(text),
                "file": str(file_path) if file_path else None,
            }

        return save_handoff

    def _ask_person_factory(self, task, agent_id, run_id, cfg):
        """ask_person(question, choices) для раннера: вопрос в карточку, ожидание."""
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
            )

        return ask_person

    def _create_tasks_factory(self, task, agent_id):
        """create_tasks(tasks) для раннера (AH-196): дети истории создаются ПО ХОДУ
        РАБОТЫ — та же доменная логика, что у блока tasks_create отчёта (AH-195):
        доменный create_task от агента прогона минует модерацию (дети сразу todo),
        коды — очередные номера проекта, идемпотентность по нормализованному
        title — общий хелпер с отчётом (helpers.active_child_titles). Колбэк
        открывает свою сессию; задача прогона не история — ошибка инструмента."""

        async def create_tasks(tasks: list[dict]) -> dict:
            from domain.model.validators import DomainError
            from usecase.story.reference import is_story
            from usecase.task.create_task import CreateTaskInput, create_task

            async with self._maker() as s:
                story = (
                    await s.execute(sa.select(Task).where(Task.id == task.id))
                ).scalar_one_or_none()
                if story is None or not await is_story(s, story):
                    raise ValueError(
                        "Задача прогона не история — подзадачи создаются только у истории"
                    )
                project = await s.get(Project, story.project_id)
                if project is None:
                    raise ValueError("Проект истории не найден")
                agent = await s.get(User, agent_id)
                if agent is None:
                    raise ValueError("Агент прогона не найден")
                # простые значения до цикла: create_task коммитит сессию
                story_id, story_code, story_priority = story.id, story.code, story.priority
                mnemonic = project.mnemonic
                active = await active_child_titles(s, story_id)
                created: list[dict] = []
                skipped: list[str] = []
                failed: list[str] = []
                for item in tasks:
                    if not isinstance(item, dict):
                        failed.append(f"элемент не объект: {str(item)[:80]}")
                        continue
                    title = norm_task_title(str(item.get("title") or ""))
                    title, desc = fit_child_title(title, str(item.get("description_md") or ""))
                    if not title:
                        failed.append("пустой title")
                        continue
                    if title in active:
                        skipped.append(title)
                        continue
                    priority = item.get("priority")
                    if priority not in ("low", "medium", "high", "critical"):
                        priority = story_priority  # нет/битый — дефолт: приоритет истории
                    try:
                        child = await create_task(
                            s,
                            agent,
                            CreateTaskInput(
                                project_mnemonic=mnemonic,
                                type_key=item.get("type_key") or "common_task",
                                title=title,
                                priority=priority,
                                author_tag="by_ai",
                                description_md=desc,
                                story_code=story_code,
                            ),
                        )
                    except DomainError as err:  # noqa: PERF203 — один элемент не роняет остальные
                        failed.append(f"«{title[:80]}» — {err.message}")
                        continue
                    created.append({"code": child.code, "title": title})
                    active.add(title)  # повтор title внутри одного вызова — тоже дубль
                s.add(
                    _chronicle(
                        story_id,
                        "agent",
                        f"Подзадачи созданы агентом по ходу работы (create_tasks: "
                        f"{len(created)} шт., пропущено дублей {len(skipped)})",
                    )
                )
                if failed:
                    s.add(
                        _chronicle(
                            story_id,
                            "agent",
                            "Не созданы подзадачи: " + "; ".join(failed)[:600],
                        )
                    )
                await s.commit()
                return {"created": created, "skipped": skipped, "failed": failed}

        return create_tasks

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
        результата (origin=agent) — агент исправляет до отчёта."""
        maker = self._maker

        async def self_check() -> dict:
            outcomes = await self._run_project_checks(
                project_root,
                cwd,
                status_key,
                status_kind,
                cfg,
                has_gate,
                base_branch=base_branch,
            )
            async with maker() as s:
                await self._record_checks(s, task.id, run_id, outcomes, origin="agent")
                await s.commit()
            return _checks_payload(outcomes)

        return self_check

    async def _command_policy_for(self, session, task, cfg) -> dict:
        from infrastructure.stand import settings_trusted_hosts, stand_path, stand_trusted_hosts
        from repository.models import Project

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
        return policy_from_settings(
            effective_cfg,
            await self._allowed_commands(session, task.project_id),
            trusted_hosts=hosts,
            task_code=task.code,
        )


def _checks_payload(outcomes: list[CheckOutcome]) -> dict:
    """Ответ harness_check агенту: машинный JSON + короткая сводка."""
    failed = [o for o in outcomes if not (o.passed and not o.unknowns)]
    lines = []
    for o in outcomes:
        mark = "✅" if (o.passed and not o.unknowns) else "❌"
        lines.append(f"{mark} {o.title}")
        if o.unknowns:
            lines.append(f"   неизвестно: {'; '.join(o.unknowns)[:300]}")
        if not o.passed and o.detail:
            lines.append(
                "   " + o.detail.strip().splitlines()[-1][:200] if o.detail.strip() else ""
            )
    summary = (
        f"Проверки: пройдено {len(outcomes) - len(failed)}/{len(outcomes)}"
        if outcomes
        else "Проверки не настроены (.harness/checks.json)"
    )
    return {
        "checks": [
            {
                "id": o.check,
                "title": o.title,
                "passed": o.passed and not o.unknowns,
                "unknowns": o.unknowns,
                "detail": (o.detail or "")[-600:],
            }
            for o in outcomes
        ],
        "passed": not failed,
        "summary": summary,
        "report": "\n".join(line for line in lines if line.strip()),
    }
