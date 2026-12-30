"""Применение перехода/форса: движок → запись → хроники (СТ §4.2.1, ФТ-ah-28…32)."""

from __future__ import annotations

import datetime as dt
import uuid

import sqlalchemy as sa
from domain.model.validators import DomainError
from domain.transition.engine import Subject, check_edge, check_force
from domain.transition.graph import load_graph
from repository.models import Chronicle, Task, User
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.task.gates import load_gate_data
from usecase.task.rights import assigned_statuses


class TransitionDenied(Exception):
    """Отказ движка: applied=False с человекочитаемой причиной и кодом отказа."""

    def __init__(self, reason: str, status_code: int = 200, code: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code
        self.code = code  # машиночитаемый код из Decision.code (миграция 0013)


def _clear_auto_latches(task: Task) -> None:
    """Вмешательство не-автомата (человек/агент/форс) — новая отправная точка:
    защёлки автозеркала сбрасываются, рёбра снова оцениваются с нуля."""
    task.auto_latches = {}


async def _subject_for(
    session: AsyncSession, actor: User | None, task: Task, kind: str | None = None
) -> Subject:
    if kind:
        return Subject(kind=kind)
    if actor is None:
        return Subject(kind="auto")
    if actor.user_type == "agent":
        if actor.is_chat_bot:
            return Subject(kind="eve", user_id=str(actor.id))
        return Subject(
            kind="agent",
            user_id=str(actor.id),
            assigned_statuses=await assigned_statuses(session, actor.id, task.task_type_id),
        )
    return Subject(kind="human", user_id=str(actor.id))


async def _load_task(session: AsyncSession, code: str) -> Task:
    # FOR UPDATE: два параллельных перевода не проходят проверку одного статуса
    task = (
        await session.execute(sa.select(Task).where(Task.code == code.upper()).with_for_update())
    ).scalar_one_or_none()
    if task is None:
        raise DomainError(f"Задача {code} не найдена", tech="task not found")
    return task


async def task_flow_version_id(session: AsyncSession, task) -> uuid.UUID:
    """Актуальная (current) версия flow типа задачи. Решение владельца
    28.10.2026: задачи всегда живут по текущей версионной модели — колонка
    task.flow_version_id хранится, но чтения правил идут по current."""
    from repository.flow_queries import current_flow_version_id

    row = await current_flow_version_id(session, task.task_type_id)
    return row or task.flow_version_id


async def apply_transition(
    session: AsyncSession,
    actor: User | None,
    code: str,
    to: str,
    *,
    subject_kind: str | None = None,
    rule_code: str | None = None,
    _allow_cascade: bool = True,
    comment: str = "",
    commit: bool = True,
    block_decision=None,
) -> Task:
    """Валидный переход по flow. Отказ по гейту → TransitionDenied (applied=False);
    отказ по правам агента → 403 + событие «запрет» (ФТ-ah-27); недопустимое ребро → 400."""
    task = await _load_task(session, code)
    subject = await _subject_for(session, actor, task, subject_kind)
    graph = await load_graph(session, await task_flow_version_id(session, task))

    if graph.edge(task.status_key, to) is None:
        raise DomainError(
            f"Переход «{task.status_key}» → «{to}» не предусмотрен flow задачи",
            tech=f"edge missing, from={task.status_key}, to={to}",
        )

    gates = await load_gate_data(session, task)
    decision = check_edge(graph, task.status_key, to, subject, gates)
    if not decision.allowed:
        # rule_code задан — переход затеял демон (печать, очередь вливаний,
        # автоправила) от имени агента этапа: это не нарушение агента
        if subject.kind == "agent" and rule_code is None:
            await _record_denial(session, task, actor, decision.reason)
        raise TransitionDenied(
            decision.reason, status_code=403 if subject.kind == "agent" else 200, code=decision.code
        )

    prev_label = graph.statuses[task.status_key].label
    prev_key = task.status_key
    task.status_key = to
    task.retry_count = 0  # счётчик попыток сбрасывается при входе в статус (ФТ-ah-33)
    task.stall_count = 0  # смена статуса — прогресс по определению (0021)
    task.notes_streak = 0  # новый этап — счёт изыскания с нуля (0039)
    # любой переход снимает отложенное слияние: задача вышла из состояния
    # ожидания очереди (ручной перевод человека — честный способ расцепить)
    task.merge_pending_since = None
    task.updated_at = dt.datetime.now(dt.timezone.utc)
    if subject.kind != "auto":
        _clear_auto_latches(task)
    if to == "blocked":
        from usecase.task.decision import mark_blocked_from

        mark_blocked_from(task, prev_key)
    if to == "blocked" and rule_code:
        task.blocked_rule = rule_code[:16]  # источник блокера — гейт M2 зеркала
    elif to == "blocked" and subject.kind in ("human", "eve"):
        # ручная блокировка человека: автоправила её не снимают (FNR-22 4.2.3 п.4)
        from domain.mirroring.predicates import MANUAL_BLOCK

        task.blocked_rule = MANUAL_BLOCK
        await _open_manual_decision(session, task, actor, block_decision, comment)
    elif prev_key == "blocked":
        # выход из blocked (человек/автомат): блокер снят — чистим причину и
        # сбрасываем бюджет прогонов: «человек разобрался», счётчик с нуля
        # (инцидент VITRINA-1: без сброса RUN_LIMIT не давал вернуть задачу)
        if task.blocked_rule == "LOOP_WATCHDOG":
            # дозор циклов: человек разобрался — счётчик пустых кругов с нуля
            task.empty_cycles = 0
        elif task.blocked_rule == "CHECK_FAIL":
            # стоп-кран проверок (FNR-19 4.1.3): человек разобрался — счёт
            # красных пачек с нуля (AC-4.1.3.5)
            task.check_fail_streak = 0
        task.blocked_reason = None
        task.blocked_rule = None
        task.blocked_from = None
        task.runs_reset_at = task.updated_at
        from usecase.task.decision import cancel_open_decisions

        await cancel_open_decisions(session, task.id)
    if task.reserved_by is not None:
        # перехват человеком/перевод: резерв снимается, агент прервёт работу (ФТ-ah-32)
        task.reserved_by = None
        task.reserved_at = None
        task.heartbeat_at = None

    session.add(
        Chronicle(
            task_id=task.id,
            event_type="transition",
            author_id=None if subject.kind == "auto" else (actor.id if actor else None),
            author_kind=subject.kind,
            rule_code=rule_code,
            message=f"Перевод: «{prev_label}» → «{graph.statuses[to].label}»"
            + (f" (правило {rule_code})" if rule_code else "")
            + (f" — {comment.strip()[:300]}" if comment.strip() else ""),
        )
    )
    from usecase.journal.notifications import on_transition

    task_for_hook = task
    task_for_hook.status_key = to
    await on_transition(session, task_for_hook, to)
    # дозор циклов (концепт «печать» 13.12): возврат с верификации без
    # продуктовой дельты — пустой круг; N подряд = процессная проблема —
    # блокировка LOOP_WATCHDOG и уведомление человеку. Коммитов не делает
    if (
        _allow_cascade
        and prev_key in ("in_review", "in_testing", "qa_ready")
        and to == "in_progress"
    ):
        from usecase.task.loop_watchdog import watch_rework

        await watch_rework(session, task, prev_key)
    if commit:
        from infrastructure.wakeup import notify_daemon

        await notify_daemon(session, f"transition:{task.code}:{to}")
        await session.commit()

    # каскад терминального статуса по связям (решение владельца 26.10.2026):
    # при отмене/закрытии задачи связанные с ней задачи получают тот же статус
    if (
        to in ("done", "canceled")
        and _allow_cascade
        and subject.kind in ("human", "eve")
        and actor is not None
    ):
        await _cascade_terminal(session, task, to, actor, visited={task.code})

    return task


async def apply_blocked(
    session: AsyncSession,
    task: Task,
    actor: User | None,
    reason: str,
    *,
    subject_kind: str,
    rule_code: str,
    commit: bool = True,
    decision=None,
    options_key: str | None = None,
) -> Task:
    """Единственная точка автоблокировки: сначала легальное ребро
    <статус>→blocked движком (с правами субъекта и уведомлениями), при его
    отсутствии — прямой write с rule_code в хронику (escape-семантика engine,
    прежнее поведение). Второй параллельный путь изменения статуса без
    rule_code — источник рассинхрона правил (анализ 30.10.2026).
    Коммит не делает (кроме внутреннего в apply_transition) — за вызывающим.
    Блоку, который снимает человек, открывается решение (0040): варианты агента
    (decision) или каталог системы по правилу (options_key — вариант правила)."""
    from domain.transition.engine import check_edge

    from usecase.task.decision import mark_blocked_from, open_block_decision
    from usecase.task.gates import load_gate_data

    mark_blocked_from(task, task.status_key)
    task.blocked_reason = reason[:500]
    await open_block_decision(
        session,
        task,
        rule_code,
        reason,
        decision=decision,
        options_key=options_key,
        author_id=actor.id if actor is not None and subject_kind == "agent" else None,
    )
    graph = await load_graph(session, await task_flow_version_id(session, task))
    decision = None
    # Агент блокирует вне рёбер flow (escape-семантика: объявить «нужно
    # участие человека» — право агента, не переход по flow). Раньше ребро
    # проверялось субъектом с ПУСТЫМИ правами (_subject_for по kind) —
    # отказ «Агент не назначен на статус…» попадал в хронику и причину
    # блокировки, агент читал его и повторял — самоподдерживающийся
    # мусор в хронике VITRINA-1, ночь 02→03.11.2026.
    if graph.edge(task.status_key, "blocked") is not None and subject_kind != "agent":
        gates = await load_gate_data(session, task)
        decision = check_edge(
            graph,
            task.status_key,
            "blocked",
            await _subject_for(session, actor, task, subject_kind),
            gates,
        )
        if decision.allowed:
            task.blocked_reason = reason[:500]
            return await apply_transition(
                session,
                actor,
                task.code,
                "blocked",
                subject_kind=subject_kind,
                rule_code=rule_code,
                commit=commit,
            )
    task.status_key = "blocked"
    task.blocked_rule = rule_code[:16] if rule_code else None
    task.updated_at = dt.datetime.now(dt.timezone.utc)
    task.blocked_reason = reason[:500]
    _clear_auto_latches(task)
    denial = decision and not decision.allowed
    session.add(
        Chronicle(
            task_id=task.id,
            event_type="transition",
            author_id=actor.id if actor is not None else None,
            author_kind=subject_kind if subject_kind in ("agent", "eve") else "auto",
            rule_code=rule_code,
            message="Автоблокировка: " + (f"{decision.reason} " if denial else "") + reason,
        )
    )
    return task


async def _cascade_terminal(
    session: AsyncSession, task: Task, to: str, actor: User, visited: set[str]
) -> None:
    """Связанные задачи (оба направления, кроме историй) получают тот же статус:
    движком, а при отсутствии ребра — форсом с причиной-каскадом. Истории
    исключены: их жизненным циклом управляют зеркала M1–M6 и зачёт ПСИ."""
    import sqlalchemy as sa
    from repository.models import TaskRelation, TaskType

    rels = (
        (
            await session.execute(
                sa.select(TaskRelation)
                .join(Task, Task.id == TaskRelation.to_task)
                .where(TaskRelation.from_task == task.id)
            )
        )
        .scalars()
        .all()
    )
    rels += (
        (
            await session.execute(
                sa.select(TaskRelation)
                .join(Task, Task.id == TaskRelation.from_task)
                .where(TaskRelation.to_task == task.id)
            )
        )
        .scalars()
        .all()
    )
    seen_ids: set = set()
    neighbor_ids: list = []
    failed: list[tuple[str, str]] = []  # (код соседа, причина) — попадают в хронику
    for rel in rels:
        if rel.id in seen_ids:
            continue
        seen_ids.add(rel.id)
        neighbor_code = rel.to_task if rel.from_task == task.id else rel.from_task
        if neighbor_code in visited:
            continue
        neighbor_ids.append(neighbor_code)
    # соседи одним joined-запросом (анализ 30.10.2026: 3-4 запроса на каждого)
    if not neighbor_ids:
        return
    neighbors = (
        await session.execute(
            sa.select(Task, TaskType.key)
            .join(TaskType, TaskType.id == Task.task_type_id)
            .where(Task.id.in_(neighbor_ids))
        )
    ).all()
    for neighbor, tkey in neighbors:
        if neighbor.status_key == to or tkey == "story":
            continue
        visited.add(neighbor.code)
        try:
            await apply_transition(session, actor, neighbor.code, to, _allow_cascade=False)
        except TransitionDenied:
            if to == "done":
                # ребра до done из произвольного статуса обычно нет — каскад форсом
                try:
                    await apply_force(
                        session, actor, neighbor.code, to, f"каскад при закрытии {task.code}"
                    )
                except (TransitionDenied, DomainError) as err:
                    failed.append((neighbor.code, str(err)))
            else:
                failed.append((neighbor.code, "нет легального ребра"))
        except DomainError as err:
            failed.append((neighbor.code, str(err)))
    # прозрачность каскада (было: молчаливый `except … pass` — отказ оставлял
    # соседа в старом статусе без следа в хронике; анализ 03.11.2026)
    if failed:
        session.add(
            Chronicle(
                task_id=task.id,
                event_type="transition",
                author_id=actor.id,
                author_kind="human",
                rule_code="CASCADE",
                message="Каскад «"
                + to
                + "» не прошёл для: "
                + "; ".join(f"{c} — {r}" for c, r in failed)[:450],
            )
        )


async def apply_force(
    session: AsyncSession, actor: User, code: str, to: str, reason: str, block_decision=None
) -> Task:
    """Форс-переход: только человек, причина обязательна, любой статус (ФТ-ah-28)."""
    task = await _load_task(session, code)
    subject = await _subject_for(session, actor, task)
    graph = await load_graph(session, await task_flow_version_id(session, task))

    decision = check_force(graph, task.status_key, to, subject, reason)
    if not decision.allowed:
        raise TransitionDenied(
            decision.reason, status_code=403 if subject.kind in ("agent", "auto") else 400
        )

    prev_key = task.status_key
    prev_label = graph.statuses[prev_key].label
    task.status_key = to
    task.retry_count = 0
    task.stall_count = 0
    task.notes_streak = 0
    task.updated_at = dt.datetime.now(dt.timezone.utc)
    _clear_auto_latches(task)
    if to == "blocked":
        # форс человека в blocked — ручная блокировка: автоправила её не снимают
        # (FNR-22 4.2.3 п.4)
        from domain.mirroring.predicates import MANUAL_BLOCK

        task.blocked_rule = MANUAL_BLOCK
        task.blocked_reason = reason.strip()[:500] or task.blocked_reason
        from usecase.task.decision import mark_blocked_from

        mark_blocked_from(task, prev_key)
        await _open_manual_decision(session, task, actor, block_decision, reason)
    elif prev_key == "blocked":
        # форс-выход из blocked: тот же контракт, что у apply_transition —
        # человек разобрался, счётчик прогонов с нуля (инцидент VITRINA-1)
        task.blocked_reason = None
        task.blocked_rule = None
        task.blocked_from = None
        task.runs_reset_at = task.updated_at
        from usecase.task.decision import cancel_open_decisions

        await cancel_open_decisions(session, task.id)
    task.reserved_by = None
    task.reserved_at = None
    task.heartbeat_at = None
    session.add(
        Chronicle(
            task_id=task.id,
            event_type="force",
            author_id=actor.id,
            author_kind="human",
            message=f"Форс: «{prev_label}» → «{graph.statuses[to].label}» — {reason.strip()} "
            "(ручное вмешательство)",
        )
    )
    from usecase.journal.notifications import on_transition

    await on_transition(session, task, to)
    await session.commit()
    return task


async def _record_denial(
    session: AsyncSession, task: Task, actor: User | None, reason: str
) -> None:
    """Событие «запрет»; повторное нарушение на том же этапе → blocked (ФТ-ah-27)."""
    session.add(
        Chronicle(
            task_id=task.id,
            event_type="denied",
            author_id=actor.id if actor else None,
            author_kind="agent",
            message=f"Попытка агента отклонена: {reason}",
        )
    )
    # счёт — с последней смены статуса: отказы прошлых этапов уже разобраны
    stage_start = (
        await session.execute(
            sa.select(sa.func.max(Chronicle.created_at)).where(
                Chronicle.task_id == task.id,
                Chronicle.event_type.in_(("transition", "force")),
            )
        )
    ).scalar_one_or_none()
    count = (
        sa.select(sa.func.count())
        .select_from(Chronicle)
        .where(Chronicle.task_id == task.id, Chronicle.event_type == "denied")
    )
    if stage_start is not None:
        count = count.where(Chronicle.created_at >= stage_start)
    denials = (await session.execute(count)).scalar_one()
    if denials >= 2:
        from usecase.task.decision import mark_blocked_from, open_block_decision

        mark_blocked_from(task, task.status_key)
        task.status_key = "blocked"
        task.blocked_reason = (
            "Агент дважды на этом этапе пытался перевести задачу так, как процесс "
            f"не разрешает. Последний отказ: {reason}. Проверьте отказ и верните "
            "задачу на нужный статус."
        )[:500]
        task.blocked_rule = "DENY"
        _clear_auto_latches(task)
        await open_block_decision(session, task, "DENY", task.blocked_reason)
        session.add(
            Chronicle(
                task_id=task.id,
                event_type="transition",
                author_kind="auto",
                rule_code="DENY",
                message="Автоблокировка: повторные нарушения прав агента",
            )
        )
    await session.commit()


async def _open_manual_decision(session, task, actor, block_decision, text: str) -> None:
    """Ручная блокировка — вопрос тому, кто будет разбираться (0040): варианты
    человека, а без них (Eve, старые вызовы) — возврат в работу по умолчанию."""
    from usecase.task.decision import open_block_decision

    if block_decision is not None and block_decision.question.strip():
        task.blocked_reason = block_decision.question.strip()[:500]
    elif text.strip():
        task.blocked_reason = text.strip()[:500]
    await open_block_decision(
        session,
        task,
        "MANUAL",
        task.blocked_reason or "",
        decision=block_decision,
        author_id=actor.id if actor is not None else None,
    )
