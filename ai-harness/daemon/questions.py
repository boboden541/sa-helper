"""Вопрос агента человеку посреди прогона: протокол «спросить — дождаться —
продолжить» (идея inbox-файла craft-anything, реализованная на таблице БД).

Демон пишет строку task_question и ждёт ответа до expires_at; карточка задачи
показывает вопрос, человек отвечает через API. Нет ответа — агент продолжает
с лучшим предположением и обязан указать его в отчёте. Открытые вопросы прогона
закрываются, когда прогон завершается (человек не отвечает в пустоту).
"""

from __future__ import annotations

import asyncio
import datetime as dt

import sqlalchemy as sa
from repository.models import TaskQuestion

POLL_SECONDS = 2.0
MAX_QUESTION = 2000
MAX_CHOICES = 8


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


async def open_question(
    maker,
    *,
    task_id,
    run_id,
    agent_id,
    question: str,
    choices: list[str] | None,
    wait_minutes: float,
    kind: str = "question",
    task_code: str | None = None,
) -> dict:
    """Пишет вопрос, поднимает уведомление «система ждёт человека» и ждёт
    ответа до истечения ожидания. Возвращает словарь-ответ инструмента."""
    text = (question or "").strip()[:MAX_QUESTION]
    clean_choices = [str(c).strip()[:200] for c in (choices or []) if str(c).strip()][:MAX_CHOICES]
    expires = _now() + dt.timedelta(minutes=max(0.0, float(wait_minutes)))
    async with maker() as s:
        row = TaskQuestion(
            task_id=task_id,
            run_id=run_id,
            agent_id=agent_id,
            kind=kind,
            question=text,
            choices=clean_choices or None,
            status="open",
            expires_at=expires,
        )
        s.add(row)
        if task_code:
            from usecase.journal.notifications import raise_event

            await raise_event(
                s,
                task_code,
                "agent_question",
                f"Агент ждёт ответа человека: {text[:160]}",
                tech_detail=text[:500],
            )
        await s.commit()
        qid = row.id
    deadline = asyncio.get_running_loop().time() + max(0.0, float(wait_minutes)) * 60
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(POLL_SECONDS)
        async with maker() as s:
            current = (
                await s.execute(sa.select(TaskQuestion).where(TaskQuestion.id == qid))
            ).scalar_one()
            if current.status == "answered":
                if task_code:
                    from usecase.journal.notifications import resolve

                    await resolve(s, task_code, ["agent_question"])
                    await s.commit()
                return _answer_dict(current)
            if current.status in ("expired", "cancelled"):
                return _answer_dict(current)
    async with maker() as s:
        row = (await s.execute(sa.select(TaskQuestion).where(TaskQuestion.id == qid))).scalar_one()
        if row.status == "open":
            row.status = "expired"
            if task_code:
                from usecase.journal.notifications import resolve

                await resolve(s, task_code, ["agent_question"])
            await s.commit()
    return _answer_dict(row)


def _answer_dict(row: TaskQuestion) -> dict:
    answered = row.status == "answered" and bool((row.answer or "").strip())
    out = {
        "answered": answered,
        "status": row.status,
        "answer": row.answer,
        "allow": row.allow if answered else None,
        "always": bool(row.always) if answered else False,
    }
    if not answered:
        out["note"] = (
            "Человек не ответил вовремя. Продолжай с лучшим предположением и "
            "ЯВНО укажи его в отчёте (summary_md и claims с confidence=inferred)."
        )
    return out


async def close_open_questions(session, run_id) -> int:
    """Прогон закончился — его открытые вопросы закрываются (status=cancelled),
    уведомление «агент ждёт ответа» снимается; вопрос остаётся в истории карточки."""
    if run_id is None:
        return 0
    rows = (
        (
            await session.execute(
                sa.select(TaskQuestion).where(
                    TaskQuestion.run_id == run_id, TaskQuestion.status == "open"
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return 0
    from repository.models import Task
    from usecase.journal.notifications import resolve

    codes = (
        (await session.execute(sa.select(Task.code).where(Task.id.in_({q.task_id for q in rows}))))
        .scalars()
        .all()
    )
    for q in rows:
        q.status = "cancelled"
    for code in codes:
        await resolve(session, code, ["agent_question"])
    return len(rows)
