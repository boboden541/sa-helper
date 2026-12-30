"""Проверка обращения к человеку при блокировке агентом (submit_report blocked).

Короткая причина видна на доске и в шапке карточки; полное обращение — один из
комментариев в журнале. Упомянутая незакрытая задача без связи «заблокирована
до» — ожидание, которое никто не снимет: агент ставит связь (relations_updates)
или уносит упоминание в «Технические детали»."""

from __future__ import annotations

import sqlalchemy as sa
from domain.model.appeal import (
    BLOCK_SECTIONS,
    BLOCK_TEMPLATE,
    DETAILS,
    appeal_problems,
    human_text,
    mentioned_tasks,
    reason_problems,
)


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


async def block_appeal_error(maker, task_id, payload: dict) -> str | None:
    """Текст отказа для агента или None — обращение годится."""
    reason = str(payload.get("blocked_reason") or "")
    raw = payload.get("comments")
    comments = [raw] if isinstance(raw, str) else [str(c) for c in (raw or []) if str(c).strip()]
    problems = reason_problems(reason)
    appeal, appeal_bad = _appeal_comment(comments)
    problems += [f"комментарий-обращение: {p}" for p in appeal_bad]
    human = human_text(appeal or "") + "\n" + reason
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
