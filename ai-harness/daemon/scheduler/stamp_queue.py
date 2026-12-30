"""Печать верификации дельты (концепт «печать», 13.12.2026): fast-path
статусов ревью/теста по действующей печати и очередь отложенных слияний.
Миксин StampQueueMixin подключается в Daemon (core)."""

from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from infrastructure.git.worktree import GitError, MergeConflict
from repository.models import Task
from sqlalchemy.ext.asyncio import AsyncSession

from daemon.scheduler.helpers import _chronicle


class StampQueueMixin:
    _STAMP_NEXT: dict[str, tuple[str, tuple[str, ...]]] = {
        "review_ready": ("review", ("in_review",)),
        "in_review": ("review", ("qa_ready", "in_testing")),
        "qa_ready": ("qa", ("in_testing",)),
        "in_testing": ("qa", ("done",)),
    }

    async def _tick_stamp_fast_path(self, session: AsyncSession) -> int:
        """Печать верификации дельты: ревью/QA одобряют конкретную дельту
        ветки; пока продуктовые файлы с зачёта не менялись, статусы ревью/
        теста проходят без агентов — по тем же рёбрам flow, что и отчёты
        (subject auto, правило STAMP). Инфраструктурные касания
        (docs/.harness/*.md) и merge-догоны main печать сохраняют
        (AH-293: семь кругов ревью на APPROVED-коде)."""
        from domain.model.validators import DomainError
        from usecase.task.transition import TransitionDenied, apply_transition
        from usecase.task.verify_stamp import stamp_valid

        rows = (
            (
                await session.execute(
                    sa.select(Task).where(
                        Task.status_key.in_(self._STAMP_NEXT),
                        Task.merge_pending_since.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        moved = 0
        for task in rows:
            kind, targets = self._STAMP_NEXT[task.status_key]
            # зелёная пачка обязательна для быстрого пути (СТ FNR-19 4.1.2):
            # красная механика не проходит «по печати старой дельты». Проекты
            # без декларации (пачек нет) не затронуты — путь работает как прежде
            from usecase.task.gates import latest_batch_verdict

            verdict, _ids = await latest_batch_verdict(session, task.id)
            if verdict == "red":
                continue
            stamp = await stamp_valid(session, task, kind)
            if stamp is None:
                continue
            agent = await self._assigned_agent(session, task)
            if agent is None:
                continue  # на статус нет назначенного агента — fast-path не действует
            # ребро проверяем ДО слияния: у flow без этого ребра (нестандартный
            # словарь стадий) печать не действует — иначе merge ушёл бы в main
            # без перехода и повторился следующим тиком
            from domain.transition.graph import load_graph
            from usecase.task.transition import task_flow_version_id

            graph = await load_graph(session, await task_flow_version_id(session, task))
            to = next((t for t in targets if graph.edge(task.status_key, t) is not None), None)
            if to is None:
                continue
            if to == "done":
                if await self._done_refusal(session, task, agent):
                    continue  # этап доделает агент — вливать без перехода нельзя
                try:
                    await self._merge_before_done(session, task)
                except MergeConflict as conflict:
                    await self._return_on_conflict(
                        session,
                        task,
                        conflict.files,
                        getattr(conflict, "violations", None),
                        note=getattr(conflict, "note", None),
                    )
                    continue
                except GitError:
                    await self._defer_merge(session, task, "печать QA действительна")
                    continue
            try:
                await apply_transition(
                    session,
                    agent,
                    task.code,
                    to,
                    rule_code="STAMP",
                    comment=(
                        f"Печать {kind}: продуктовая дельта ветки с зачёта "
                        f"{stamp.head_commit} не менялась — этап пройден без агентов"
                    ),
                    commit=False,
                )
                moved += 1
            except (TransitionDenied, DomainError):
                # flow этого типа задачи не содержит ребра — задача живёт как прежде
                await session.rollback()
                continue
        if moved:
            await session.commit()
        return moved

    async def _tick_merge_queue(self, session: AsyncSession) -> int:
        """Очередь отложенных слияний: VERIFIED-отчёт принят (merge_pending),
        прогон не сгорает и не перезапускается — демон повторяет merge каждый
        тик, сериализованно (один merge за тик — гонки догонов исключены).
        Успех → done; затянувшееся ожидание — уведомление человеку."""
        from usecase.journal.notifications import raise_event, resolve
        from usecase.task.transition import apply_transition

        task = (
            await session.execute(
                sa.select(Task)
                .where(
                    Task.merge_pending_since.is_not(None),
                    Task.status_key.in_(("qa_ready", "in_testing")),
                )
                .order_by(Task.merge_pending_since)
                .limit(1)
            )
        ).scalar_one_or_none()
        if task is None:
            return 0
        agent = await self._assigned_agent(session, task)
        if agent is None:
            return 0
        refusal = await self._done_refusal(session, task, agent)
        if refusal:
            # после VERIFIED что-то изменилось (план, чеклист, связи) — ждать
            # нечего: очередь снимается, этап продолжает агент
            task.merge_pending_since = None
            session.add(
                _chronicle(
                    task.id,
                    "STAMP",
                    "Вливание из очереди отменено: переход в «Готово» сейчас не разрешён "
                    f"({refusal[:300]}) — этап продолжит агент",
                )
            )
            await resolve(session, task.code, ["merge_deferred"])
            await session.commit()
            return 0
        try:
            await self._merge_before_done(session, task)
        except MergeConflict as conflict:
            # 26.12.2026 (AH-384): конфликт кода с веткой истории — повтор
            # каждый тик его не разрешит; задача возвращается разработчику с
            # перечнем файлов (работа ревью/теста сохранена — прицельный круг)
            return await self._return_on_conflict(
                session,
                task,
                conflict.files,
                getattr(conflict, "violations", None),
                note=getattr(conflict, "note", None),
            )
        except GitError as err:
            from daemon.scheduler.story_pack import StoryPackPending

            if isinstance(err, StoryPackPending):
                # FNR-22 4.2.5: пакет истории исполняется — ждать штатно; задача
                # уходит в конец очереди, чтобы не держать вливания других историй
                task.merge_pending_since = dt.datetime.now(dt.timezone.utc)
                await session.commit()
                return 0
            # одно уведомление на эпизод ожидания: закрытое человеком не
            # поднимается заново, пока задача не выйдет из очереди (было:
            # повтор на каждом тике после закрытия — 5 штук по AH-388)
            episode = task.merge_pending_since
            noted = (
                await session.execute(
                    sa.text(
                        "SELECT count(*) FROM notification "
                        "WHERE event_key = 'merge_deferred' AND code = :c "
                        "AND (resolved_at IS NULL OR created_at >= :since)"
                    ),
                    {"c": task.code, "since": episode},
                )
            ).scalar_one()
            if not noted:
                await raise_event(
                    session,
                    task.code,
                    "merge_deferred",
                    f"{task.code}: VERIFIED принят, слияние отложено — checkout "
                    f"занят или конфликт; очередь повторяет каждый тик ({str(err)[:160]})",
                    str(err)[:500],
                )
            await session.commit()
            return 0
        task.merge_pending_since = None
        await apply_transition(
            session,
            agent,
            task.code,
            "done",
            rule_code="STAMP",
            comment="Слияние выполнено очередью демона — VERIFIED-зачёт применён",
            commit=False,
        )
        await resolve(session, task.code, ["merge_deferred"])
        await session.commit()
        return 1

    async def _return_on_conflict(
        self, session: AsyncSession, task, files: list[str], violations=None, note=None
    ) -> int:
        """Конфликт вливания → задача обратно в работу разработчику с точным
        поручением; уведомление очереди снимается (ждать нечего). violations —
        удаление сданной работы соседей (СТ FNR-22 4.1.2): перечень уходит в
        комментарий (контекст следующих прогонов) и хронику задачи и истории."""
        from usecase.journal.notifications import resolve
        from usecase.task.transition import TransitionDenied, apply_transition

        listing = ", ".join(files[:10]) + (f" (и ещё {len(files) - 10})" if len(files) > 10 else "")
        task.merge_pending_since = None
        # ребро возврата — runner=agent: переход от назначенного агента этапа
        # (как и «→ done» очереди), auto его не исполняет
        agent = await self._assigned_agent(session, task)
        from daemon.scheduler.story_pack import PackRegression

        if isinstance(violations, PackRegression):
            comment = self._note_pack_regression(session, task, agent, violations)
            rule = "MERGE_GUARD"
        elif violations:
            if await self._sibling_loss_repeats(session, task, violations):
                return await self._ask_supersede(session, task, violations)
            comment = await self._note_sibling_loss(session, task, agent, violations)
            rule = "MERGE_GUARD"
        elif note:  # FNR-22: готовый текст остановки (замороженные пути и т. п.)
            from daemon.scheduler.merge_stop_note import note_merge_stop

            comment = await note_merge_stop(session, task, agent, note)
            rule = "MERGE_GUARD"
        else:
            comment = (
                f"Проверено, но вливание в ветку истории даёт конфликт: {listing}. "
                "Разработчику: git merge <ветка истории из контекста>, объединить обе "
                "стороны (правки соседних задач не выбрасывать), тесты, коммит, переход."
            )
            rule = "MERGE_CONFLICT"
        try:
            if agent is None:
                raise TransitionDenied("нет назначенного агента этапа")
            # _allow_cascade=False: возврат по конфликту — не «пустой круг» для
            # дозора циклов (работа проверена, нужна только интеграция)
            await apply_transition(
                session,
                agent,
                task.code,
                "in_progress",
                rule_code=rule,
                _allow_cascade=False,
                comment=comment,
                commit=False,
            )
        except TransitionDenied as denied:
            session.add(
                _chronicle(
                    task.id,
                    "engine",
                    (
                        "Регрессия проверок истории"
                        if isinstance(violations, PackRegression)
                        else "Удаление сданной работы соседей"
                        if violations
                        else "Конфликт вливания"
                    )
                    + f": {listing}; возврат разработчику не применён — "
                    f"{getattr(denied, 'reason', denied)}",
                )
            )
        await resolve(session, task.code, ["merge_deferred"])
        await session.commit()
        return 0

    async def _note_sibling_loss(self, session: AsyncSession, task, agent, violations) -> str:
        """Перечень удаляемой сданной работы (СТ FNR-22 4.1.2 п. 6, UI 5.4):
        хроника задачи и истории начинается с «Вливание остановлено:» — по
        этому маркеру контекст следующего прогона показывает перечень."""
        from infrastructure.git.merge_guard import loss_listing, loss_summary
        from infrastructure.git.protected_paths import ProtectedFileDeletion, deletion_texts
        from repository.models import TaskComment

        if isinstance(violations[0], ProtectedFileDeletion):  # СТ FNR-22 4.6.6
            head, body = deletion_texts(violations)
        else:
            summary = loss_summary(violations)
            listing = loss_listing(violations)
            head = f"Вливание остановлено: задача удаляет сданную работу соседних задач ({summary})"
            body = (
                f"{head}.\nСосед → файл → строк соседа → первые строки:\n{listing}\n"
                "Разработчику: верни удалённое (работа соседей сдана и влита в ветку истории). "
                "Если мешают старые тесты — переписывай тесты под постановку, а не код под "
                "тесты. Чужую сданную работу не откатывать. Возвращать удалённое комментариями "
                "или мёртвым кодом нельзя — это обход защиты, ревьюер вернёт задачу. Если "
                "постановка требует переделать работу соседа (например, экран делается заново "
                "по прототипу) — удалённое не возвращай и сдай работу как есть: при повторной "
                "остановке система спросит человека, заменяет ли задача эту работу."
            )
        session.add(_chronicle(task.id, "MERGE_GUARD", body))
        if task.story_id:
            session.add(_chronicle(task.story_id, "MERGE_GUARD", f"{task.code}: {head}"))
        if agent is not None:
            session.add(TaskComment(task_id=task.id, author_id=agent.id, body=body[:4000]))
        return f"{head}. Перечень — в комментарии и хронике задачи."

    @staticmethod
    async def _sibling_loss_repeats(session: AsyncSession, task, violations) -> bool:
        """Защита уже останавливала вливание этой задачи, а разработчик удалённое не
        вернул — замена, похоже, задумана: решает человек, а не новый круг."""
        from infrastructure.git.protected_paths import ProtectedFileDeletion
        from repository.models import Chronicle

        if isinstance(violations[0], ProtectedFileDeletion):
            return False
        earlier = (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(Chronicle)
                .where(
                    Chronicle.task_id == task.id,
                    Chronicle.rule_code == "MERGE_GUARD",
                    Chronicle.message.like("Вливание остановлено: задача удаляет сданную работу%"),
                )
            )
        ).scalar_one()
        return earlier > 0

    async def _ask_supersede(self, session: AsyncSession, task, violations) -> int:
        from infrastructure.git.merge_guard import loss_summary
        from usecase.journal.notifications import resolve
        from usecase.task.decision import merge_guard_decision
        from usecase.task.transition import apply_blocked

        codes = sorted({v.sibling for v in violations})
        reason = (
            "Вливание снова остановлено: задача удаляет сданную работу соседних задач "
            f"({loss_summary(violations)}), а разработчик её не вернул — похоже, замена "
            "задумана. Решите, заменяет ли задача эту работу."
        )
        await self._note_sibling_loss(session, task, None, violations)
        task.merge_pending_since = None
        await apply_blocked(
            session,
            task,
            None,
            reason,
            subject_kind="auto",
            rule_code="MERGE_GUARD",
            decision=merge_guard_decision(reason, codes),
            commit=False,
        )
        await resolve(session, task.code, ["merge_deferred"])
        await session.commit()
        return 0

    def _note_pack_regression(self, session: AsyncSession, task, agent, regression) -> str:
        """Вливание ломает зелёные проверки истории (СТ FNR-22 4.2.5 п. 2, UI 5.4):
        маркер «Вливание остановлено:» — перечень в контексте следующего прогона."""
        from repository.models import TaskComment

        ref = f"check:{str(regression.batch_id)[:8]}"
        head = (
            f"Вливание остановлено: ломает проверки истории — {len(regression.failed)} "
            f"(пачка предварительного слияния {ref})"
        )
        body = (
            f"{head}.\nУпали проверки, зелёные на ветке истории:\n"
            + "\n".join(f"- {title}" for title in regression.failed[:20])
            + "\nРазработчику: исправь регрессию в своей ветке (проверки приёмки истории "
            "не менять — их ведёт задача «Проверки приёмки»), затем переход."
        )
        session.add(_chronicle(task.id, "MERGE_GUARD", body))
        if task.story_id:
            session.add(_chronicle(task.story_id, "MERGE_GUARD", f"{task.code}: {head}"))
        if agent is not None:
            session.add(TaskComment(task_id=task.id, author_id=agent.id, body=body[:4000]))
        return f"{head}. Перечень — в комментарии и хронике задачи."

    @staticmethod
    async def _assigned_agent(session: AsyncSession, task):
        """Назначенный агент статуса (матрица Assignment): рёбра этапов —
        runner=agent, subject auto их не исполняет."""
        from repository.models import Assignment, User

        return (
            await session.execute(
                sa.select(User)
                .join(Assignment, Assignment.user_id == User.id)
                .where(
                    Assignment.task_type_id == task.task_type_id,
                    Assignment.status_key == task.status_key,
                    User.user_type == "agent",
                    User.is_service.is_(False),
                )
                .order_by(Assignment.position)
                .limit(1)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def _done_refusal(session: AsyncSession, task, agent) -> str | None:
        """Почему агент этапа сейчас не может перевести задачу в «Готово». Проверка
        ДО вливания, как в отчётном пути: иначе код уходил в ветку истории, а
        задача оставалась на этапе (AH-498, 30.12)."""
        from domain.transition.engine import check_edge
        from domain.transition.graph import load_graph
        from usecase.task.gates import load_gate_data
        from usecase.task.transition import _subject_for, task_flow_version_id

        graph = await load_graph(session, await task_flow_version_id(session, task))
        subject = await _subject_for(session, agent, task)
        gates = await load_gate_data(session, task)
        decision = check_edge(graph, task.status_key, "done", subject, gates)
        return None if decision.allowed else decision.reason

    async def _defer_merge(self, session: AsyncSession, task, reason: str) -> None:
        """Отложить слияние: прогон не сгорает, задача ждёт очередь (тик не
        перезапускает этап — launch пропускает merge_pending)."""
        if task.merge_pending_since is None:
            task.merge_pending_since = dt.datetime.now(dt.timezone.utc)
        session.add(
            _chronicle(
                task.id,
                "engine",
                f"{reason} — слияние отложено в очередь демона "
                "(checkout занят или конфликт; ретраи каждый тик)",
            )
        )
        await session.commit()
