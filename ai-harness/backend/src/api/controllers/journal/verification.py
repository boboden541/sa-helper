"""Верификация и диалог (миграция 0021): вопросы агента человеку, реестр
неизвестностей, история программных проверок, «всегда разрешать» команды."""

from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from repository.models import Task, TaskCheck, TaskQuestion, Unknown, User
from sqlalchemy.ext.asyncio import AsyncSession
from usecase.journal.notifications import resolve as resolve_notification

from api.controllers.journal._common import _400
from api.deps import get_actor, get_session
from api.middleware.errors import ApiError

router = APIRouter()

_HISTORY_LIMIT = 30


async def _task(session: AsyncSession, code: str) -> Task:
    task = (
        await session.execute(sa.select(Task).where(Task.code == code.upper()))
    ).scalar_one_or_none()
    if task is None:
        raise ApiError(404, f"Задача {code} не найдена")
    return task


def _question_out(q: TaskQuestion, who: str | None) -> dict:
    return {
        "id": str(q.id),
        "kind": q.kind,
        "question": q.question,
        "choices": q.choices or [],
        "options": [
            {"label": o.get("label", ""), "effect": o.get("effect", "")} for o in (q.options or [])
        ],
        "recommended": q.recommended,
        "status": q.status,
        "answer": q.answer,
        "allow": q.allow,
        "always": q.always,
        "answeredBy": who,
        "createdAt": q.created_at.isoformat(),
        "answeredAt": q.answered_at.isoformat() if q.answered_at else None,
        "expiresAt": q.expires_at.isoformat() if q.expires_at else None,
    }


async def _questions(session, task_id) -> list[dict]:
    rows = (
        await session.execute(
            sa.select(TaskQuestion, User.name)
            .outerjoin(User, User.id == TaskQuestion.answered_by)
            .where(TaskQuestion.task_id == task_id)
            .order_by(
                (TaskQuestion.status != "open"),
                TaskQuestion.created_at.desc(),
            )
            .limit(_HISTORY_LIMIT)
        )
    ).all()
    return [_question_out(q, who) for q, who in rows]


def _unknown_out(u: Unknown) -> dict:
    return {
        "id": str(u.id),
        "question": u.question,
        "severity": u.severity,
        "status": u.status,
        "probes": u.probes or [],
        "evidenceFor": u.evidence_for or [],
        "evidenceAgainst": u.evidence_against or [],
        "resolution": u.resolution,
        "createdAt": u.created_at.isoformat(),
        "updatedAt": u.updated_at.isoformat() if u.updated_at else None,
    }


async def _unknowns(session, task_id) -> list[dict]:
    rows = (
        (
            await session.execute(
                sa.select(Unknown)
                .where(Unknown.task_id == task_id)
                .order_by((Unknown.status == "resolved"), Unknown.created_at)
                .limit(_HISTORY_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    return [_unknown_out(u) for u in rows]


def _check_out(c: TaskCheck) -> dict:
    return {
        "id": str(c.id),
        "batchId": str(c.batch_id),
        "origin": c.origin,
        "check": c.check,
        "title": c.title,
        "passed": c.passed,
        "unknowns": c.unknowns or [],
        "claims": c.claims or [],
        "detail": c.detail,
        "durationMs": c.duration_ms,
        "artifacts": c.artifacts,
        "createdAt": c.created_at.isoformat(),
    }


async def _latest_checks(session, task_id) -> list[dict]:
    latest = (
        await session.execute(
            sa.select(TaskCheck.batch_id)
            .where(TaskCheck.task_id == task_id)
            .order_by(TaskCheck.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return []
    rows = (
        (
            await session.execute(
                sa.select(TaskCheck)
                .where(TaskCheck.task_id == task_id, TaskCheck.batch_id == latest)
                .order_by(TaskCheck.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [_check_out(c) for c in rows]


def _claim_out(c) -> dict:
    return {
        "id": str(c.id),
        "text": c.text,
        "confidence": c.confidence,
        "status": c.status,
        "evidence": c.evidence or [],
        "verification": c.verification or [],
        "createdAt": c.created_at.isoformat(),
    }


async def _latest_claims(session, task_id) -> list[dict]:
    from repository.models import TaskClaim

    latest_run = (
        await session.execute(
            sa.select(TaskClaim.run_id)
            .where(TaskClaim.task_id == task_id)
            .order_by(TaskClaim.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    rows = (
        (
            await session.execute(
                sa.select(TaskClaim)
                .where(
                    TaskClaim.task_id == task_id,
                    TaskClaim.run_id.is_not_distinct_from(latest_run),
                )
                .order_by(TaskClaim.created_at)
                .limit(_HISTORY_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    return [_claim_out(c) for c in rows]


async def card_verification(session, task) -> dict:
    """Данные оракулов для карточки задачи (build_task_card)."""
    return {
        "questions": await _questions(session, task.id),
        "unknowns": await _unknowns(session, task.id),
        "checks": await _latest_checks(session, task.id),
        "claims": await _latest_claims(session, task.id),
    }


# ---------- вопросы агента ----------


@router.get("/tasks/{code}/questions")
async def questions_view(
    code: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    task = await _task(session, code)
    return {"items": await _questions(session, task.id)}


class AnswerIn(BaseModel):
    answer: str = Field(default="", max_length=2000)
    # номер выбранного варианта решения (с нуля); без него — свободный ответ
    choice: int | None = None
    # для kind=command: разрешение и «всегда разрешать» эту команду
    allow: bool | None = None
    always: bool = False
    model_config = ConfigDict(extra="forbid")


@router.post("/tasks/{code}/questions/{question_id}/answer")
@_400
async def question_answer(
    code: str,
    question_id: str,
    payload: AnswerIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    from api._params import uuid_or_400

    task = await _task(session, code)
    qid = uuid_or_400(question_id, "Вопрос")
    q = (
        await session.execute(
            sa.select(TaskQuestion).where(TaskQuestion.id == qid, TaskQuestion.task_id == task.id)
        )
    ).scalar_one_or_none()
    if q is None:
        raise ApiError(404, "Вопрос не найден")
    if q.status != "open":
        raise ApiError(409, f"Вопрос уже закрыт ({q.status})")
    text = payload.answer.strip()
    if not text and payload.choice is None:
        raise ApiError(400, "Ответ пустой: выберите вариант или напишите ответ")
    if q.kind == "decision":
        from usecase.task.decision import answer_decision

        outcome = await answer_decision(session, actor, task, q, choice=payload.choice, text=text)
        return await _answered(session, task, q, actor, outcome)
    if q.kind == "command":
        # выбор из карточки: «Разрешить» / «Разрешить всегда» / «Запретить»;
        # произвольный текст трактуем по первому слову — единый разбор с демоном
        from domain.verification.command_policy import consent_verdict

        parsed_allow, parsed_always = consent_verdict(text)
        q.allow = payload.allow if payload.allow is not None else parsed_allow
        q.always = bool(payload.always or parsed_always)
    else:
        q.allow = None
        q.always = False
    q.answer = text
    q.status = "answered"
    q.answered_by = actor.id
    q.answered_at = dt.datetime.now(dt.timezone.utc)
    if q.kind == "command" and q.allow and q.always and q.question:
        from usecase.settings.command_policy import remember_command

        # вопрос хранит текст команды после первой строки
        command = q.question.split("\n", 1)[1].strip() if "\n" in q.question else ""
        if command:
            await remember_command(session, task.project_id, command)
    outcome = None
    if (
        q.kind == "question"
        and task.status_key == "blocked"
        and task.blocked_rule
        in (
            "AGENT_REPORT",
            "MANUAL",
            None,
        )
    ):
        # ответ на вопрос остановленной задачи — это решение: задача возвращается
        # туда, где её остановили, ответ агент увидит в контексте (0040)
        from usecase.task.decision import return_to_work

        outcome = await return_to_work(
            session, actor, task.code, comment=f"Ответ человека: {text[:200]}"
        )
    return await _answered(session, task, q, actor, outcome)


async def _answered(session, task, q, actor, outcome: dict | None) -> dict:
    still_open = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(TaskQuestion)
            .where(TaskQuestion.task_id == task.id, TaskQuestion.status == "open")
        )
    ).scalar_one()
    if not still_open:
        await resolve_notification(session, task.code, ["agent_question"])
    await session.flush()
    await session.refresh(q)
    from infrastructure.wakeup import notify_daemon

    await notify_daemon(session, f"question_answered:{task.code}")
    await session.commit()
    out = {"ok": True, "question": _question_out(q, actor.name)}
    if outcome is not None:
        out["resumed"] = bool(outcome.get("applied"))
        out["status"] = outcome.get("status")
        out["reason"] = outcome.get("reason")
    return out


@router.get("/waiting")
async def waiting_view(
    session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    """«Ждут вас»: решения по остановкам, вопросы агентов и блоки без решения."""
    from usecase.task.waiting import waiting_items

    return {"items": await waiting_items(session)}


# ---------- неизвестности ----------


@router.get("/tasks/{code}/unknowns")
async def unknowns_view(
    code: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    task = await _task(session, code)
    return {"items": await _unknowns(session, task.id)}


class ResolveIn(BaseModel):
    resolution: str = Field(min_length=1, max_length=2000)
    model_config = ConfigDict(extra="forbid")


@router.post("/tasks/{code}/unknowns/{unknown_id}/resolve")
@_400
async def unknown_resolve(
    code: str,
    unknown_id: str,
    payload: ResolveIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    from api._params import uuid_or_400

    task = await _task(session, code)
    uid = uuid_or_400(unknown_id, "Неизвестность")
    u = (
        await session.execute(
            sa.select(Unknown).where(Unknown.id == uid, Unknown.task_id == task.id)
        )
    ).scalar_one_or_none()
    if u is None:
        raise ApiError(404, "Неизвестность не найдена")
    if u.status == "resolved":
        raise ApiError(409, "Неизвестность уже закрыта")
    u.status = "resolved"
    u.resolution = payload.resolution.strip()
    from repository.models import Chronicle

    session.add(
        Chronicle(
            task_id=task.id,
            event_type="agent",
            author_id=actor.id,
            author_kind="human",
            rule_code="UNKNOWN",
            message=f"Неизвестность закрыта человеком: {u.question[:120]} — {u.resolution[:200]}",
        )
    )
    await session.flush()
    await session.refresh(u)
    await session.commit()
    return {"ok": True, "unknown": _unknown_out(u)}


# ---------- проверки и доказательства ----------


@router.get("/tasks/{code}/checks")
async def checks_history(
    code: str,
    limit: int = 30,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    task = await _task(session, code)
    rows = (
        (
            await session.execute(
                sa.select(TaskCheck)
                .where(TaskCheck.task_id == task.id)
                .order_by(TaskCheck.created_at.desc())
                .limit(max(1, min(limit, 200)))
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [_check_out(c) for c in rows],
        "latest": await _latest_checks(session, task.id),
    }


@router.get("/tasks/{code}/claims")
async def claims_view(
    code: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    task = await _task(session, code)
    return {"items": await _latest_claims(session, task.id)}


# ---------- «всегда разрешать» команды ----------


@router.get("/tasks/{code}/allowed-commands")
async def allowed_commands_view(
    code: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    from usecase.settings.command_policy import allowed_commands

    task = await _task(session, code)
    return {"items": await allowed_commands(session, task.project_id)}


class CommandIn(BaseModel):
    command: str = Field(min_length=1, max_length=2000)
    model_config = ConfigDict(extra="forbid")


@router.delete("/tasks/{code}/allowed-commands")
@_400
async def allowed_command_forget(
    code: str,
    payload: CommandIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    from usecase.settings.command_policy import forget_command

    task = await _task(session, code)
    removed = await forget_command(session, task.project_id, payload.command)
    await session.commit()
    return {"ok": True, "removed": removed}
