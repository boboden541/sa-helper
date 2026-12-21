"""Откат последнего перехода задачи (AH-375): служебный доменный undo мимо рёбер графа.

Пресеты flow не содержат обратных рёбер для частых случаев (у common_task у
in_progress нет ребра к todo; blocked→in_review — runner auto_or_agent), поэтому
undo выполняется не движком переходов, а прямой записью status_key. Прежний
статус восстанавливается из сообщения хроники «Перевод: «X» → «Y»»/«Форс: …».

Откатывается строго ПОСЛЕДНИЙ переход (последнее событие
event_type IN (transition, force)) и только при соблюдении правил безопасности:
автор — человек; повторный undo запрещён; терминальный статус не откатывается;
после перехода не должно быть прогона агента или отчёта (сверху уже есть
продуктовая работа — undo накрыл бы её). Событие создания задачи («Задача
создана…») пишется с event_type=transition (usecase/task/create_task.py), но
переходом не считается — до него статуса не было, откатывать нечего. Счётчики,
blocked_* и reserved_* не трогаются — откат меняет только status_key и updated_at.

Все отказы правил — RevertOutcome(applied=False, reason=…): HTTP 200 с русской
причиной, не 500. Коммит — на вызывающем (как у apply_transition).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

import sqlalchemy as sa
from domain.model.validators import DomainError
from domain.transition.graph import load_graph
from repository.models import Chronicle, Task, TaskArtifact, TaskRun, User
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.task.transition import TransitionDenied, task_flow_version_id

# Сообщения хроники, подлежащие откату: «Перевод: «X» → «Y»» / «Форс: «X» → «Y» — …»
_MESSAGE_RE = re.compile(r"^(Перевод|Форс):\s*«(.+?)»\s*→\s*«(.+?)»")


@dataclass(frozen=True)
class RevertOutcome:
    """Результат отката: applied/reason для API, status — восстановленный ключ."""

    applied: bool
    reason: str | None = None
    status: str | None = None


def _refuse(reason: str) -> RevertOutcome:
    return RevertOutcome(applied=False, reason=reason, status=None)


async def revert_last_transition(
    session: AsyncSession, actor: User | None, code: str, *, commit: bool = True
) -> RevertOutcome:
    """Откат последнего перехода задачи к прежнему статусу. Отказы правил —
    applied=False с человекочитаемой причиной; актор не человек → 403."""
    task = (
        await session.execute(
            sa.select(Task).where(Task.code == code.upper()).with_for_update()
        )
    ).scalar_one_or_none()
    if task is None:
        raise DomainError(f"Задача {code} не найдена", tech="task not found")

    # откат — ручное вмешательство: агенты и автоматы отменять чужой ход не могут
    if actor is None or actor.user_type != "human":
        raise TransitionDenied("Откат перехода доступен только человеку", status_code=403)

    graph = await load_graph(session, await task_flow_version_id(session, task))
    current = graph.status(task.status_key)

    # событие создания задачи пишется как event_type="transition" («Задача
    # создана, стартовый статус…», usecase/task/create_task.py), но переходом
    # не является: до него статуса не было, откатывать нечего — не считаем его
    # кандидатом, иначе свежая задача получает отказ «не удалось определить
    # прежний статус» вместо честного «нет переходов» (ревью AH-375, A1)
    last = (
        await session.execute(
            sa.select(Chronicle)
            .where(
                Chronicle.task_id == task.id,
                Chronicle.event_type.in_(("transition", "force")),
                sa.or_(
                    Chronicle.message.is_(None),
                    Chronicle.message.notlike("Задача создана%"),
                ),
            )
            .order_by(Chronicle.created_at.desc(), Chronicle.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if last is None:
        return _refuse("Нет переходов для отката — задача не меняла статус после создания")
    if last.author_kind != "human":
        return _refuse(
            "Последний переход выполнен не человеком "
            f"({last.author_kind or 'неизвестно'}) — откат недоступен"
        )
    if (last.rule_code or "") == "REVERT":
        return _refuse("Последний переход — уже откат (REVERT), повторный undo недоступен")
    if current is not None and current.is_terminal:
        return _refuse(f"Текущий статус «{current.label}» терминальный — откат недоступен")

    # сверху перехода уже есть работа агента или отчёт — undo накрыл бы её след
    run_after = (
        await session.execute(
            sa.select(TaskRun.id)
            .where(TaskRun.task_id == task.id, TaskRun.started_at >= last.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    if run_after is not None:
        return _refuse("После перехода запущен прогон агента — откат недоступен")
    artifact_after = (
        await session.execute(
            sa.select(TaskArtifact.id)
            .where(TaskArtifact.task_id == task.id, TaskArtifact.created_at >= last.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    if artifact_after is not None:
        return _refuse("После перехода создан отчёт — откат недоступен")

    # прежний статус — из сообщения хроники: «Перевод: «X» → «Y»» / «Форс: …»
    matched = _MESSAGE_RE.match(last.message or "")
    if matched is None:
        return _refuse(
            "Не удалось определить прежний статус: "
            "сообщение последнего перехода не распознано"
        )
    prev_label, to_label = matched.group(2), matched.group(3)
    if current is None or to_label != current.label:
        return _refuse(
            "Не удалось определить прежний статус: последний переход в хронике "
            f"не приводит в текущий статус «{current.label if current else task.status_key}»"
        )
    by_label: dict[str, list[str]] = {}
    for status_def in graph.statuses.values():
        by_label.setdefault(status_def.label, []).append(status_def.key)
    candidates = by_label.get(prev_label, [])
    if len(candidates) > 1:
        return _refuse(
            f"Не удалось определить прежний статус: неоднозначное имя «{prev_label}»"
        )
    if not candidates:
        return _refuse(
            "Не удалось определить прежний статус: статус "
            f"«{prev_label}» не найден в текущей версии flow"
        )
    prev_key = candidates[0]

    # только status_key (+updated_at): счётчики, blocked_*, reserved_* — не трогаем
    task.status_key = prev_key
    task.updated_at = dt.datetime.now(dt.timezone.utc)
    session.add(
        Chronicle(
            task_id=task.id,
            event_type="transition",
            author_id=actor.id,
            author_kind="human",
            rule_code="REVERT",
            message=f"Откат: «{to_label}» → «{prev_label}» (undo)",
        )
    )
    from usecase.journal.notifications import on_transition

    await on_transition(session, task, prev_key)
    if commit:
        from infrastructure.wakeup import notify_daemon

        await notify_daemon(session, f"transition:{task.code}:{prev_key}")
        await session.commit()
    return RevertOutcome(applied=True, reason=None, status=prev_key)
