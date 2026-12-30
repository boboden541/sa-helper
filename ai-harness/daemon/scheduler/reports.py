"""Применение отчётов агентов: переходы, чеклисты, связи, слияние.

Вынесено из scheduler.py (рефакторинг 04.11.2026 — лимит 800 строк);
поведение не менялось. Миксин ReportMixin подключается в Daemon (core).
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Project, Task

from daemon.runner.reservation import release_reservation
from daemon.scheduler.helpers import (
    CHILD_TAGS_TOTAL_LIMIT,
    _chronicle,
    active_child_titles,
    blocked_reason_from_summary,
    fit_child_title,
    log,
    norm_task_title,
    normalize_child_tags,
    stage_passport_chronicle,
)


class ReportMixin:
    async def _apply_report(
        self, session, task, agent, report, cfg, run_id: str | None = None
    ) -> None:
        """Применение отчёта: одна транзакция (_apply_report_txn), затем блок
        tasks_create — дети истории создаются ОТДЕЛЬНОЙ транзакцией ПОСЛЕ
        успешного коммита отчёта: доменный create_task коммитит сам
        (create_task.py:175), звать его внутри единой транзакции отчёта нельзя.
        Порядок «сначала дети, потом связи по их кодам» соблюдается между
        прогонами: коды детей агент узнаёт только в контексте следующего
        прогона (контракт agent_runner REPORT_CONTRACT) — к тому моменту дети
        уже созданы. Сбой создания не теряется: повторный прогон досоздаёт по
        идемпотентности title (AH-195)."""
        from daemon.scheduler.owner_source import fallback_report_error

        owner_err = await fallback_report_error(session, task, report)
        if owner_err and report.proposed_transition:
            report.proposed_transition = None
            session.add(
                _chronicle(task.id, "engine", f"Переход не применён (резервный канал): {owner_err}")
            )
            await session.commit()
        applied = await self._apply_report_txn(session, task, agent, report, cfg, run_id)
        if applied and report.tasks_create:
            try:
                await self._apply_tasks_create(task, agent, report, cfg)
            except Exception:  # noqa: BLE001 — отчёт уже закоммичен: сбой создания
                # детей не отменяет переход (повторный прогон досоздаст)
                log.exception("tasks_create apply failed: %s", task.code)
        if applied and getattr(report, "stack_op", None):
            try:
                await self._apply_stack_op(task, run_id, report)
            except Exception:  # noqa: BLE001 — отказ операции текстом в хронику
                log.exception("stack_op apply failed: %s", task.code)

    async def _apply_report_txn(
        self, session, task, agent, report, cfg, run_id: str | None = None
    ) -> bool:
        """Отчёт агента применяется ОДНОЙ транзакцией (0021): хроника, артефакт,
        связи, чеклист, переход/блокировка и освобождение резерва либо commitятся
        вместе, либо не применяются вовсе. Раньше каждый кусок коммитился сам —
        сбой посередине оставлял «чеклист закрыт, переход не сделан».
        Возвращает True, если отчёт закоммичен (блок tasks_create применяется
        только тогда); False — задача ушла со статусу прогона, отчёт чужой."""
        from domain.flow.behaviors import NAIVE_REVIEW, has_behavior
        from infrastructure.git.worktree import GitError, MergeConflict
        from repository.models import Chronicle, Task, TaskComment, TaskRun
        from usecase.task.transition import TransitionDenied, apply_transition

        from daemon.questions import close_open_questions

        task = (await session.execute(sa.select(Task).where(Task.code == task.code))).scalar_one()
        # прогон закончился: его открытые вопросы закрываются (человек не отвечает в пустоту)
        await close_open_questions(session, run_id)
        # гвард параллельного режима: задача ушла со статуса прогона. Статус
        # прогона берём из БД (память процесса может не иметь записи). Кем
        # уведено — решает судьбу отчёта: автомат (действие самого агента
        # сработало автоправило зеркала) — отчёт применяется целиком; раньше
        # он отбрасывался и весь этап повторялся заново. Уведено человеком/
        # сосед-агентом — отчёт сохраняется комментарием, чеклист и переход
        # не трогаются
        run_row = None
        if run_id:
            run_row = (
                await session.execute(sa.select(TaskRun).where(TaskRun.id == str(run_id)))
            ).scalar_one_or_none()
        run_meta = self._runs.get(str(run_id)) or {}
        run_status = (run_row.status_key if run_row else None) or run_meta.get("status_key")
        stale = bool(run_status) and task.status_key != run_status
        if stale:
            from daemon.scheduler.helpers import left_by_auto

            stolen_by_auto = bool(run_row) and await left_by_auto(
                session, task.id, run_row.started_at
            )
            if not stolen_by_auto:
                if report.summary_md:
                    from repository.models import TaskComment

                    session.add(
                        TaskComment(
                            task_id=task.id,
                            author_id=agent.id,
                            body=(
                                "[незавершённый отчёт] статус задачи изменился, пока агент "
                                f"работал на «{run_status}» — переход и чеклист не применены:\n"
                                + report.summary_md[:3500]
                            ),
                        )
                    )
                await release_reservation(
                    session,
                    task.id,
                    run_id,
                    "interrupted",
                    "задача ушла со статуса — прогон остановлен",
                    reason_code="stale_status",
                    commit=False,
                )
                await session.commit()
                return False
            session.add(
                Chronicle(
                    task_id=task.id,
                    event_type="agent",
                    author_id=agent.id,
                    author_kind="agent",
                    message=(
                        "Отчёт применён post factum: задачу уведело автозеркало "
                        f"со статуса «{run_status}» — итоги этапа сохранены"
                    ),
                )
            )
        else:
            session.add(
                Chronicle(
                    task_id=task.id,
                    event_type="agent",
                    author_id=agent.id,
                    author_kind="agent",
                    message=f"Отчёт агента: {report.summary_md[:300]}",
                )
            )

        if report.dossier_path and not task.dossier_path:
            # каталог документов этапа сообщает первый агент; следующие этапы
            # получают путь в контексте прогона (не ищут его в отчётах)
            task.dossier_path = report.dossier_path
            session.add(_chronicle(task.id, "dossier", f"Досье задачи: {report.dossier_path}"))
        # артефакт этапа (ФТ-ah-38): отчёт из JSON-отчёта агента получает новую
        # версию; без записи гейт cond_artifact честно отклонял переход — агент
        # делал работу, отчёт терялся (дефект 29.10.2026, нашли на AH-130)
        if report.artifact_md and report.artifact_kind in (
            "dev_report",
            "review_report",
            "qa_report",
        ):
            from repository.models import TaskArtifact

            ver = (
                await session.execute(
                    sa.text(
                        "SELECT coalesce(max(version),0)+1 FROM task_artifact "
                        "WHERE task_id = :t AND kind = :k"
                    ),
                    {"t": str(task.id), "k": report.artifact_kind},
                )
            ).scalar_one()
            session.add(
                TaskArtifact(
                    task_id=task.id,
                    kind=report.artifact_kind,
                    version=ver,
                    body_md=report.artifact_md,
                    created_by=agent.id,
                )
            )
            session.add(
                _chronicle(
                    task.id, "agent", f"Артефакт {report.artifact_kind} v{ver} записан агентом"
                )
            )
        await self._apply_relations(session, task, report)
        await self._apply_checklist_updates(session, task, report)
        # Комментарии отчёта — в карточку задачи (контракт: комментарии
        # обязательны при любом исходе; вставка ДО стражей — post-factum
        # применение не теряет голос агента, AH-278). Дедуп (AH-374 22.12:
        # ~40% комментариев карточки — байт-в-байт повторы из повторных
        # проводок): текст, который агент уже публиковал здесь, не пишется.
        existing_bodies = set(
            (
                await session.execute(
                    sa.select(TaskComment.body)
                    .where(TaskComment.task_id == task.id, TaskComment.author_id == agent.id)
                    .order_by(TaskComment.created_at.desc())
                    .limit(50)
                )
            ).scalars()
        )
        seen: set[str] = set()
        for comment in (str(c).strip() for c in report.comments[:8]):
            key = comment[:2000]
            if not key or key in existing_bodies or key in seen:
                continue
            seen.add(key)
            session.add(TaskComment(task_id=task.id, author_id=agent.id, body=key))
        # AH-380: страховка немого перехода — отчёт применился, а комментариев
        # нет: демон сам публикует итог отчёта от имени агента (лимит 2000).
        if report.summary_md.strip() and not any(str(c).strip() for c in report.comments[:8]):
            session.add(
                TaskComment(
                    task_id=task.id,
                    author_id=agent.id,
                    body=(
                        "[итог прогона] Агент сдал этап без комментариев — итог из отчёта:\n"
                        + report.summary_md.strip()[:1800]
                    )[:2000],
                )
            )

        # Паспорт этапа (решение владельца 22.12, AH-374): стоимость работы — в хронику сразу
        passport = stage_passport_chronicle(task.id, run_row) if run_row is not None else None
        if passport is not None:
            from daemon.scheduler.helpers import run_mix_suffix

            passport.message += await run_mix_suffix(session, run_id)
            session.add(passport)

        if stale:
            # уведено автоматом: артефакт/связи/чеклист применены выше,
            # переход не делается — статус уже другой; попытка не сжигается
            await release_reservation(
                session,
                task.id,
                run_id,
                "success",
                "задачу уведело автозеркало — отчёт применён",
                reason_code="stale_status",
                commit=False,
            )
            await session.commit()
            return True

        if report.outcome_code == "soft_turns":
            # плановая смена сессии: не дефект и не вина агента — попытку не
            # сжигаем (иначе задача блокируется после 3 «смен», VITRINA-1,
            # 02.11.2026), исход interrupted даёт максимальную паузу до
            # следующей смены; чеклист/артефакт/связи применены выше
            session.add(
                _chronicle(
                    task.id, "agent", "Смена сессии (мягкий лимит ходов) — прогресс сохранён"
                )
            )
            await self._finish_staying(
                session, task, cfg, run_id, "interrupted", report.summary_md[:200], "soft_turns"
            )
            return True

        if report.status == "success" and await has_behavior(session, task, NAIVE_REVIEW):
            # Фикс AH-278 (16.12): вердикт ПСИ-ревизии доставляется отчётом
            # прогона, а не POST-ом агента в живой контур — дважды упирались
            # в согласие-хук (AH-185, AH-278). Флаг psi_manager_approved/
            # rejected открывает авто-рёбра M3b/M3c — их применяет автозеркало.
            # Поведение статуса (naive_review), не литеральный ключ (ФНР-16).
            psi_verdict, psi_note = report.psi_verdict, report.psi_note or ""
            if psi_verdict is None:
                # Надёжная доставка (AH-278, 17.12): resumed-сессии ревизора
                # теряли JSON-поле psi_verdict, оставляя вердикт только в
                # тексте артефакта/сводки — «Вердикт: false» ревизор пишет
                # стабильно, читаем его оттуда.
                import re

                text = "\n".join(t for t in (report.artifact_md, report.summary_md) if t)
                matched = re.search(
                    r"[Вв]ердикт\s*[:—-]\s*(true|false)|\bverdict\b\s*[:=]\s*(true|false)",
                    text,
                )
                if matched:
                    psi_verdict = (matched.group(1) or matched.group(2)) == "true"
                    psi_note = psi_note or report.summary_md[:2000]
            if psi_verdict is not None:
                from domain.model.validators import DomainError
                from usecase.story.psi import set_manager_review

                try:
                    await set_manager_review(session, task.code, agent, psi_verdict, psi_note)
                except DomainError as err:
                    session.add(
                        _chronicle(
                            task.id,
                            "agent",
                            f"Вердикт ревизии ПСИ не применён: {err.message}",
                        )
                    )

        if report.status == "success" and not report.proposed_transition:
            # агент не предложил переход — задача остаётся на статусе; повтор
            # откладывается паузой (_next_retry_at: success на том же статусе)
            session.add(
                _chronicle(
                    task.id, "agent", "Отчёт без предложенного перехода — повторный запуск отложен"
                )
            )
            await self._finish_staying(session, task, cfg, run_id, "success", None, None)
            return True
        if report.status == "success" and report.proposed_transition:
            to = report.proposed_transition.get("to")
            try:
                # Слияние перед done — ТОЛЬКО по легальному ребру: раньше merge
                # запускался до проверки перехода, и «done» из статуса без ребра
                # (например todo→done) давал ложный «Конфликт слияния» вместо
                # честного «переход отклонён» и сжигал попытки прогона.
                from domain.transition.engine import check_edge
                from domain.transition.graph import load_graph
                from usecase.task.gates import load_gate_data
                from usecase.task.transition import _subject_for, task_flow_version_id

                subject = await _subject_for(session, agent, task)
                graph = await load_graph(session, await task_flow_version_id(session, task))
                decision = check_edge(
                    graph, task.status_key, to, subject, await load_gate_data(session, task)
                )
                if not decision.allowed:
                    # ребро исполняет автомат: агент сделал своё дело, переход
                    # выполнит автозеркало. Отказ здесь сжигал попытку и
                    # повторял этап целиком (декомпозитор историй предлагал
                    # todo→in_progress, не зная, что ребро — auto). Для истории
                    # пересчитываем зеркало прямо сейчас; не-истории остаётся
                    # честный отказ (auto-рёбра с when живут на историях)
                    if decision.code == "RUNNER_AGENT":
                        edge = graph.edge(task.status_key, to)
                        if edge is not None and edge.runner == "auto":
                            from usecase.story.mirror import recompute_story_mirroring
                            from usecase.story.reference import is_story

                            if await is_story(session, task):
                                await recompute_story_mirroring(session, task)
                                await self._finish_staying(
                                    session,
                                    task,
                                    cfg,
                                    run_id,
                                    "success",
                                    "переход по auto-ребру выполнит автомат",
                                    None,
                                )
                                return True
                    raise TransitionDenied(decision.reason, code=decision.code)
                # печать верификации (концепт «печать» 13.12): APPROVED/VERIFIED
                # привязываются к дельте ветки — пока продуктовые файлы не
                # менялись, fast-path тика проходит статусы без агентов
                src_st = graph.status(task.status_key)
                dst_st = graph.status(to)
                if to == "qa_ready" or (
                    src_st is not None
                    and dst_st is not None
                    and src_st.kind == "review"
                    and dst_st.kind == "acceptance"
                ):
                    await self._mint_stamp_safe(session, task, "review")
                if to == "done" and task.task_type_id:
                    await self._mint_stamp_safe(session, task, "qa")
                    await self._merge_before_done(session, task)
                # ФТ-FNR15-07: агентский переход комментирует система —
                # выжимка отчёта в хронику перехода (след «что сделано»)
                task = await apply_transition(
                    session, agent, task.code, to, comment=report.summary_md[:500], commit=False
                )
            except MergeConflict as conflict:
                # 26.12.2026 (AH-384): конфликт кода с веткой истории — очередь
                # его не разрешит (12 ч повторов); сразу разработчику с файлами.
                # Без rollback: артефакт и чеклист VERIFIED-отчёта уже в этой
                # транзакции — их коммитит возврат (как _defer_merge ниже)
                task_id = task.id
                await self._return_on_conflict(
                    session,
                    task,
                    conflict.files,
                    getattr(conflict, "violations", None),
                    note=getattr(conflict, "note", None),
                )
                await release_reservation(
                    session,
                    task_id,
                    run_id,
                    "success",
                    "вливание в ветку истории: конфликт — задача возвращена разработчику",
                    commit=True,
                )
                return True
            except GitError:
                # отложенное слияние (концепт «печать» 13.12): VERIFIED/APPROVED
                # отчёт принят — работа этапа НЕ повторяется и попытка не
                # сгорает; merge откладывается в очередь демона (ретраи каждый
                # тик, сериализованно). Прежняя семантика «конфликт отдаётся
                # агенту» сжигала полный круг этапов на каждый догон main
                # (AH-293: семь кругов на APPROVED-коде).
                await self._defer_merge(session, task, "слияние по отчёту не удалось")
                await self._finish_staying(
                    session,
                    task,
                    cfg,
                    run_id,
                    "success",
                    "merge deferred — слияние отложено в очередь демона",
                    None,
                )
                return True
            except TransitionDenied as denied:
                task.retry_count += 1
                session.add(_chronicle(task.id, "engine", f"Переход отклонён: {denied.reason}"))
                await self._finish_staying(
                    session,
                    task,
                    cfg,
                    run_id,
                    "failed",
                    denied.reason,
                    denied.code or "denied_gate",
                )
                return True
        elif report.status == "blocked":
            from usecase.task.transition import apply_blocked

            from daemon.scheduler.migration_limit import agent_block_rule

            # AH-379 (инцидент AH-377): причина блокировки — из поля blocked_reason
            # отчёта НАПРЯМУЯ (полная связная фраза «что мешает и что нужно»).
            # Выжимка из хвоста summary — fallback легаси-отчётов без поля (JSON
            # последней строкой мимо инструмента): там начало причины обрывалось
            # («…очнице (одна цепочка…») и не читалось на карточке.
            reason = report.blocked_reason or blocked_reason_from_summary(report.summary_md)
            decision = None
            if len(report.choices) >= 2:
                # решение для человека (0040): обращение агента + его варианты
                from usecase.task.decision import choice_decision

                from daemon.scheduler.appeal_check import _appeal_comment

                appeal, _bad = _appeal_comment(report.comments)
                decision = choice_decision(appeal or reason, report.choices, report.recommended)
            await apply_blocked(
                session,
                task,
                agent,
                reason,
                subject_kind="agent",
                rule_code=await agent_block_rule(session, task),
                commit=False,
                decision=decision,
            )
            await release_reservation(session, task.id, run_id, "blocked", commit=False)
            await session.commit()
            return True
        else:
            if report.outcome_code == "provider_unreachable":
                # провайдер недоступен — вина среды, попытку не сжигаем
                # (ФТ-ah-35). Основной путь — except-путь демона по stderr
                # (is_provider_unreachable); ветка остаётся защитной: раннер
                # (или тестовый скрипт) может вернуть такой отчёт напрямую
                # (контракт закреплён test_provider_flap)
                await release_reservation(
                    session,
                    task.id,
                    run_id,
                    "failed",
                    report.summary_md[:500],
                    reason_code="provider_unreachable",
                    commit=False,
                )
                await session.commit()
                return True
            from daemon.scheduler.helpers import ATTEMPT_FREE_OUTCOMES

            if report.outcome_code not in ATTEMPT_FREE_OUTCOMES:
                task.retry_count += 1
            # run_id обязателен: легаси-вызов без него закрывает ВСЕ активные
            # прогоны задачи — в параллельной матрице гасил строку живого соседа
            # и снимал резерв до его завершения (анализ 06.11.2026).
            # reason_code — точный исход раннера (timeout_start/timeout_work/
            # turns_limit/no_report): по нему resume и targeted-retry решают
            # (раньше всё писалось generic-ом no_transition, и resume молча
            # не находил обрывов для продолжения сессии)
            await self._finish_staying(
                session,
                task,
                cfg,
                run_id,
                "failed",
                report.summary_md[:500],
                report.outcome_code or "no_transition",
            )
            return True

        # строка достижима только после УСПЕШНО применённого перехода
        await release_reservation(session, task.id, run_id, "success", commit=False)
        await session.commit()
        return True

    async def _finish_staying(
        self,
        session,
        task,
        cfg,
        run_id,
        outcome: str,
        detail: str | None,
        reason_code: str | None,
    ) -> None:
        """Задача остаётся на статусе: освобождаем резерв и тем же коммитом
        проверяем стагнацию (N прогонов подряд без изменений → blocked)."""
        if outcome == "failed" and reason_code == "context_migration":
            # FNR-21 FR-6.2: миграция контекста — плановая смена сессии, не провал:
            # исход interrupted даёт капсулу в следующем прогоне без паузы ретрая
            outcome = "interrupted"
        stalled = await self._maybe_block_stalled(session, task, cfg)
        if stalled:
            outcome = "blocked"
            detail = task.blocked_reason
            reason_code = "NO_PROGRESS"
        await release_reservation(
            session, task.id, run_id, outcome, detail, reason_code=reason_code, commit=False
        )
        await session.commit()

    async def _apply_checklist_updates(self, session, task, report) -> None:
        """Upsert-семантика (дефект 29.10.2026: пункт с item_position при пустом
        чеклисте тихо не применялся — UPDATE не попадал ни в одну строку, и
        декомпозиция Планировщика пропадала, гейт отклонял переход, сжигая
        попытки по ~100К токенов). Пункта нет или чеклиста нет — создаём."""
        from usecase.journal.checklist_rules import (
            ChecklistRejected,
            check_update,
            deferral_markers,
        )

        applied = 0
        skipped_kinds: list[str] = []
        rejected: list[str] = []
        markers = await deferral_markers(session)
        for upd in report.checklist_updates:
            kind = upd.get("checklist_kind")
            new_status = upd.get("new_status")
            if kind not in ("developer", "reviewer", "tester", "psi"):
                # тот же allowlist, что в checklist_put: агент не создаёт
                # чеклисты произвольного вида, влияющие на чеклист-гейты
                # (анализ 30.10.2026)
                if kind:
                    skipped_kinds.append(str(kind))
                continue
            if not kind or not new_status:
                continue
            position = upd.get("item_position")
            # резервный канал отчёта (без проверки в сессии) — те же правила
            # честного статуса, что у checklist_sync (FNR-22 4.1.1)
            try:
                new_status, reason = check_update(upd, markers)
            except ChecklistRejected as err:
                rejected.append(err.message)
                continue
            chk = (
                await session.execute(
                    sa.text("SELECT id FROM checklist WHERE task_id = :t AND kind = :k"),
                    {"t": str(task.id), "k": kind},
                )
            ).first()
            if chk is None:
                chk = (
                    await session.execute(
                        sa.text(
                            "INSERT INTO checklist (id, task_id, kind) "
                            "VALUES (gen_random_uuid(), :t, :k) RETURNING id"
                        ),
                        {"t": str(task.id), "k": kind},
                    )
                ).first()
            if position is not None:
                updated = (
                    await session.execute(
                        sa.text(
                            "UPDATE checklist_item ci SET status = :s, reason = :r, "
                            "text = coalesce(:x, text) "
                            "FROM checklist c WHERE c.id = ci.checklist_id AND c.task_id = :t "
                            "AND c.kind = :k AND ci.position = :p RETURNING ci.id"
                        ),
                        {
                            "s": new_status,
                            "r": reason,
                            "t": str(task.id),
                            "k": kind,
                            "p": position,
                            "x": upd.get("text"),
                        },
                    )
                ).first()
                if updated is not None:
                    applied += 1
                    continue
            if not upd.get("text"):
                continue
            pos = (
                position
                if position is not None
                else (
                    await session.execute(
                        sa.text(
                            "SELECT coalesce(max(position),0)+1 FROM checklist_item "
                            "WHERE checklist_id = :c"
                        ),
                        {"c": str(chk[0])},
                    )
                ).scalar_one()
            )
            await session.execute(
                sa.text(
                    "INSERT INTO checklist_item "
                    "(id, checklist_id, position, kind, text, status, reason) "
                    "VALUES (gen_random_uuid(), :c, :p, 'item', :x, :s, :r) "
                    "ON CONFLICT DO NOTHING"
                ),
                {"c": str(chk[0]), "p": pos, "x": upd["text"], "s": new_status, "r": reason},
            )
            applied += 1
        if applied:
            session.add(
                _chronicle(task.id, "agent", f"Чеклист обновлён агентом ({applied} пункт(ов))")
            )
        if skipped_kinds:
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    "Типы чеклистов вне реестра пропущены: "
                    + ", ".join(sorted(set(skipped_kinds)))[:300],
                )
            )
        if rejected:
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    "Пункты чеклиста из отчёта не приняты: " + "; ".join(rejected)[:500],
                )
            )

    async def _apply_relations(self, session, task, report) -> int:
        """Связи из отчёта агента (relations_updates): blocked_by / do_after.
        Охраны как в API: существование задачи, не самозащёлка, без дублей."""
        from repository.models import TaskRelation

        applied = 0
        for rel in report.relations_updates:
            kind, other_code = rel.get("kind"), str(rel.get("task_code") or "").upper()
            if kind not in ("do_after", "blocked_by") or not other_code:
                continue
            other = (
                await session.execute(sa.select(Task).where(Task.code == other_code))
            ).scalar_one_or_none()
            if other is None or other.id == task.id:
                continue
            dup = (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(TaskRelation)
                    .where(
                        TaskRelation.from_task == task.id,
                        TaskRelation.to_task == other.id,
                        TaskRelation.kind == kind,
                    )
                )
            ).scalar_one()
            if dup:
                continue
            session.add(TaskRelation(from_task=task.id, to_task=other.id, kind=kind))
            applied += 1
        if applied:
            session.add(_chronicle(task.id, "agent", f"Связи обновлены агентом ({applied} шт.)"))
        return applied

    async def _apply_tasks_create(self, task, agent, report, cfg: dict | None = None) -> None:
        """Блок tasks_create отчёта (AH-195): дети истории создаются доменным
        create_task от агента прогона — агент + история минуют модерацию и
        стартуют сразу todo (create_task.py skip_moderation), коды — очередные
        номера проекта (project.next_number), ref_version истории растёт на
        каждого ребёнка (bump_reference). Зовётся отдельной транзакцией ПОСЛЕ
        коммита отчёта: create_task коммитит сам.

        Охраны: задача прогона не история — блок игнорируется с записью в
        хронику (защита от сирот без story_id). Идемпотентность — сверка
        нормализованного title с действующими (не терминальными) детьми
        истории: совпадение — пропуск. Отказ одного элемента (DomainError:
        title 65–200 против лимита валидации ≤64, неизвестный type_key) не
        роняет остальные — неудачные попадают в хронику с причиной; битый
        priority заменяется приоритетом истории, отсутствующий type_key —
        common_task."""
        from domain.model.validators import DomainError
        from usecase.story.reference import is_story
        from usecase.task.create_task import CreateTaskInput, create_task

        async with self._maker() as s:
            story = (
                await s.execute(sa.select(Task).where(Task.id == task.id))
            ).scalar_one_or_none()
            if story is None:
                return
            if not await is_story(s, story):
                s.add(
                    _chronicle(
                        story.id,
                        "agent",
                        "Блок tasks_create проигнорирован: задача прогона не история — "
                        "подзадачи создаются только у истории",
                    )
                )
                await s.commit()
                return
            project = await s.get(Project, story.project_id)
            if project is None:
                return
            # простые значения до цикла: create_task коммитит сессию, ORM-объекты
            # после коммита не читаем
            story_id, story_code, story_priority = story.id, story.code, story.priority
            mnemonic = project.mnemonic
            # действующие дети — общий хелпер сверки по title с инструментом
            # create_tasks (AH-196); одна реализация, не две
            active_titles = await active_child_titles(s, story_id)
            created: list[str] = []
            skipped = 0
            failed: list[str] = []
            # FNR-22: те же правила плана детей, что у инструмента create_tasks
            from daemon.scheduler.child_plan_rules import check_children_batch, link_after

            mode = (cfg or {}).get("daemon.task_spec_check") or "off"
            plan = await check_children_batch(s, story, list(report.tasks_create), mode)
            for item in [] if plan.blocked else plan.items:
                title = norm_task_title(str(item.get("title") or ""))
                title, desc = fit_child_title(title, str(item.get("description_md") or ""))
                if not title:
                    continue  # парсер фильтрует пустые — защита от ручной сборки отчёта
                if title in active_titles:
                    skipped += 1
                    continue
                if (bad := plan.item_problems(item)) and plan.mode == "strict":
                    failed.append(f"«{title[:80]}» — " + "; ".join(bad))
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
                            # AH-378: теги ребёнка из отчёта; DomainError лимита
                            # ловится общим обработчиком — элемент в хронику
                            tags=normalize_child_tags(item.get("tags")),
                            max_tags=CHILD_TAGS_TOTAL_LIMIT,
                            description_md=desc,
                            story_code=story_code,
                        ),
                    )
                except DomainError as err:  # noqa: PERF203 — один элемент не роняет остальные
                    failed.append(f"«{title[:80]}» — {err.message}")
                    continue
                await plan.after_create(s, child, item)
                created.append(child.code)
                active_titles.add(title)  # повтор title внутри одного отчёта — тоже дубль
            failed += await link_after(s, plan)
            s.add(
                _chronicle(
                    story_id,
                    "agent",
                    f"Задачи декомпозиции созданы агентом "
                    f"({len(created)} шт., пропущено дублей {skipped})",
                )
            )
            if failed:
                s.add(
                    _chronicle(
                        story_id, "agent", "Не созданы подзадачи: " + "; ".join(failed)[:600]
                    )
                )
            await s.commit()

    async def _mint_stamp_safe(self, session, task, kind: str) -> None:
        """Печать верификации (концепт «печать» 13.12): зачёт привязывается к
        HEAD ветки на момент одобрения отчёта. Нет ветки/репозитория — печати
        нет, этапы идут как прежде; сбой git печать не создаёт."""
        from infrastructure.git.worktree import GitError
        from usecase.task.verify_stamp import mint_stamp

        try:
            await mint_stamp(session, task, kind)
        except GitError:
            log.info("stamp mint skipped for %s (%s)", task.code, kind, exc_info=True)
