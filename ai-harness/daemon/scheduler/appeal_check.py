"""Проверка обращения к человеку при блокировке агентом (submit_report blocked).

Короткая причина видна на доске и в шапке карточки; полное обращение — один из
комментариев в журнале. Упомянутая незакрытая задача без связи «заблокирована
до» — ожидание, которое никто не снимет: агент ставит связь (relations_updates)
или уносит упоминание в «Технические детали»."""

from __future__ import annotations

import re

import sqlalchemy as sa
from domain.model.appeal import (
    BLOCK_SECTIONS,
    BLOCK_TEMPLATE,
    DETAILS,
    appeal_problems,
    choices_problems,
    human_text,
    mentioned_tasks,
    reason_problems,
)

# лимит ходов — плановая смена сессии: демон продолжит сам, человек не нужен
_TURN_LIMIT = re.compile(
    r"лимит\w*\s+ход\w*|мягк\w*\s+лимит\w*|нуж(?:ен|на)\s+следующ\w*\s+(?:прогон|сесси)"
    r"|не\s+успе\w*\s+в\s+(?:этом|текущ\w*)\s+(?:прогон|сесси)",
    re.IGNORECASE,
)
TURN_LIMIT_NOTE = (
    "лимит ходов — не причина блокировки: смена сессии происходит сама, следующая "
    "продолжит с чеклиста и заметок. Сдай промежуточный отчёт status=success без перехода"
)
OPEN_CHOICE_NOTE = (
    "у задачи уже открыт твой вопрос с вариантами и рекомендацией — по правилу «не звать "
    "и не ждать» продолжай по рекомендованному варианту и сдай отчёт без блока; ответ "
    "человека учтёт следующая сессия"
)
CHOICES_NOTE = (
    "блок — это решение для человека: дай choices — 2–4 короткие подписи вариантов (до 120 "
    "знаков, без жаргона; последствия каждого — в разделе «Варианты» обращения) и "
    "recommended — один из них текстом или номером. Выбор человека сам вернёт задачу в "
    "работу и придёт тебе комментарием. Ждёшь связанную задачу — варианты не нужны: "
    "поставь связь blocked_by"
)


async def _open_choice_question(maker, task_id) -> bool:
    if maker is None:
        return False
    from repository.models import TaskQuestion

    async with maker() as s:
        found = (
            await s.execute(
                sa.select(TaskQuestion.id)
                .where(
                    TaskQuestion.task_id == task_id,
                    TaskQuestion.status == "open",
                    TaskQuestion.kind == "question",
                    sa.func.jsonb_array_length(TaskQuestion.choices) >= 2,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
    return found is not None


def _appeal_comment(comments: list[str]) -> tuple[str | None, list[str]]:
    """(обращение, его недочёты): первый комментарий без недочётов или лучший кандидат."""
    best: tuple[str | None, list[str]] = (None, ["нет комментария-обращения"])
    for c in comments:
        problems = appeal_problems(c, BLOCK_SECTIONS)
        if not problems:
            return c, []
        if best[0] is None or len(problems) < len(best[1]):
            best = (c, problems)
    return best


async def _unlinked_open_tasks(maker, task_id, codes: set[str], payload: dict) -> list[str]:
    if not codes or maker is None:
        return []
    from domain.mirroring.predicates import CHILD_CLOSED
    from repository.models import Task, TaskRelation

    planned = {
        str(r.get("task_code") or "").strip()
        for r in (payload.get("relations_updates") or [])
        if isinstance(r, dict) and r.get("kind") == "blocked_by"
    }
    async with maker() as s:
        me = await s.get(Task, task_id)
        if me is None:
            return []
        story_code = None
        if me.story_id:
            story_code = (
                await s.execute(sa.select(Task.code).where(Task.id == me.story_id))
            ).scalar_one_or_none()
        rows = (
            await s.execute(
                sa.select(Task.id, Task.code, Task.status_key).where(
                    Task.code.in_(sorted(codes)), Task.project_id == me.project_id
                )
            )
        ).all()
        linked = set(
            (
                await s.execute(
                    sa.select(TaskRelation.to_task).where(
                        TaskRelation.from_task == me.id, TaskRelation.kind == "blocked_by"
                    )
                )
            ).scalars()
        )
    return sorted(
        code
        for tid, code, status in rows
        if code not in (me.code, story_code)
        and status not in CHILD_CLOSED
        and tid not in linked
        and code not in planned
    )


def agent_decision(report, reason: str):
    """Решение для человека из блока агента (0040): обращение + варианты; без
    вариантов — None (блок «жду связанную задачу» или каталог системы)."""
    if len(report.choices) < 2:
        return None
    from usecase.task.decision import choice_decision

    appeal, _bad = _appeal_comment(report.comments)
    return choice_decision(appeal or reason, report.choices, report.recommended)


def _choice_problems(payload: dict) -> list[str]:
    raw = payload.get("choices")
    if isinstance(raw, str):
        raw = raw.split("\n")
    choices = [str(c).strip() for c in (raw or []) if str(c).strip()]
    recommended = str(payload.get("recommended") or "").strip() or None
    if len(choices) < 2 or not recommended:
        return [CHOICES_NOTE]
    return choices_problems(choices, recommended)


async def _waits_for_links(maker, task_id, payload: dict) -> bool:
    """Блок «жду связанную задачу» снимется сам — решения человека не требует."""
    planned = any(
        isinstance(r, dict) and r.get("kind") == "blocked_by"
        for r in (payload.get("relations_updates") or [])
    )
    if planned or maker is None:
        return planned
    from repository.models import Task
    from usecase.task.blockers import open_blocker_count

    async with maker() as s:
        task = await s.get(Task, task_id)
        return bool(task is not None and await open_blocker_count(s, task))


async def block_appeal_error(maker, task_id, payload: dict) -> str | None:
    """Текст отказа для агента или None — обращение годится."""
    reason = str(payload.get("blocked_reason") or "")
    raw = payload.get("comments")
    comments = [raw] if isinstance(raw, str) else [str(c) for c in (raw or []) if str(c).strip()]
    problems = reason_problems(reason)
    appeal, appeal_bad = _appeal_comment(comments)
    problems += [f"комментарий-обращение: {p}" for p in appeal_bad]
    human = human_text(appeal or "") + "\n" + reason
    if _TURN_LIMIT.search(human):
        problems.append(TURN_LIMIT_NOTE)
    if await _open_choice_question(maker, task_id):
        problems.append(OPEN_CHOICE_NOTE)
    if not await _waits_for_links(maker, task_id, payload):
        problems += _choice_problems(payload)
    waiting = await _unlinked_open_tasks(maker, task_id, mentioned_tasks(human), payload)
    if waiting:
        listed = ", ".join(waiting)
        problems.append(
            f"упомянута незакрытая задача без связи: {listed}. Если ждёшь её — добавь "
            f'relations_updates [{{"task_code": "{waiting[0]}", "kind": "blocked_by"}}]: '
            "блок снимется сам, когда она вольётся; если не ждёшь — перенеси упоминание "
            f"в «{DETAILS}»"
        )
    if not problems:
        return None
    return (
        "Блокировку читает человек — системный аналитик, не разработчик. Исправь: "
        + "; ".join(problems)
        + ". blocked_reason — одна-две фразы без жаргона (видна на доске). Один из "
        "comments — обращение по шаблону:\n" + BLOCK_TEMPLATE
    )
