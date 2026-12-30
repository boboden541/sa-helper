"""Контроллер переходов: transitions + force + карточка с гейтами (СТ §4.2.1)."""

from __future__ import annotations

from domain.model.validators import DomainError
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from repository.models import Task, User
from sqlalchemy.ext.asyncio import AsyncSession
from usecase.task.revert import revert_last_transition
from usecase.task.transition import TransitionDenied, apply_force, apply_transition

from api.deps import get_actor, get_session
from api.dto.task_dto import TaskCardOut
from api.middleware.errors import ApiError

router = APIRouter(prefix="/api/v1/tasks", tags=["transitions"])


class BlockChoices(BaseModel):
    """Ручная блокировка — вопрос тому, кто будет разбираться (0040): что
    случилось и минимум два варианта решения; рекомендованный — номер с единицы."""

    question: str | None = None
    choices: list[str] | None = None
    recommended: int | None = None


class TransitionIn(BlockChoices):
    to: str
    reason: str | None = None
    # ФТ-FNR15-07: ручной переход требует комментария (что сделано, почему перевод)
    comment: str = ""
    model_config = ConfigDict(extra="forbid")


class ForceIn(BlockChoices):
    to: str
    reason: str | None = None
    model_config = ConfigDict(extra="forbid")


class ResumeIn(BaseModel):
    comment: str = ""
    model_config = ConfigDict(extra="forbid")


MANUAL_BLOCK_HINT = (
    "Ручная блокировка — это вопрос тому, кто будет разбираться: опишите, что случилось, "
    "и дайте минимум два варианта решения"
)


def _manual_block_decision(payload: BlockChoices, actor: User, fallback: str):
    """None — не блокировка человеком; иначе решение или ApiError 400."""
    if payload.to != "blocked" or actor.user_type == "agent":  # type: ignore[attr-defined]
        return None
    from usecase.task.decision import choice_decision

    choices = [c.strip() for c in (payload.choices or []) if c and c.strip()]
    question = (payload.question or fallback or "").strip()
    if len(choices) < 2 or not question:
        raise ApiError(400, MANUAL_BLOCK_HINT)
    if any(len(c) > 120 for c in choices):
        raise ApiError(400, "Подпись варианта — до 120 знаков; подробности — в описании")
    return choice_decision(question, choices, payload.recommended)


class TransitionResult(BaseModel):
    applied: bool
    reason: str | None = None
    status: str | None = None  # куда вернулась задача («Снять блокировку»)


class RevertResult(BaseModel):
    applied: bool
    reason: str | None = None
    # восстановленный ключ статуса (только при applied=true)
    status: str | None = None


async def _load_task_or_404(session: AsyncSession, code: str) -> Task:
    task = (await session.execute(sa_select_task(code))).scalar_one_or_none()
    if task is None:
        raise ApiError(404, f"Задача {code} не найдена")
    return task


def sa_select_task(code: str):
    import sqlalchemy as sa

    return sa.select(Task).where(Task.code == code.upper())


@router.post("/{code}/transitions", response_model=TransitionResult)
async def transition_view(
    code: str,
    payload: TransitionIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    task = await _load_task_or_404(session, code)
    # ФТ-FNR15-07: след «что сделано» сохраняется, но пустой комментарий больше
    # не блокирует кнопку (решение владельца 25.12: «ничего не могу сделать с
    # задачей в блоке») — система подставляет нейтральный след
    comment = payload.comment.strip() or "Перевод вручную (без комментария)"
    block = _manual_block_decision(payload, actor, payload.comment)
    try:
        await apply_transition(
            session, actor, task.code, payload.to, comment=comment, block_decision=block
        )
    except TransitionDenied as denied:
        if denied.status_code == 403:
            raise ApiError(403, denied.reason)
        return TransitionResult(applied=False, reason=denied.reason)
    except DomainError as err:
        raise ApiError(400, err.message, tech=err.tech)
    return TransitionResult(applied=True)


@router.post("/{code}/force", response_model=TransitionResult)
async def force_view(
    code: str,
    payload: ForceIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    task = await _load_task_or_404(session, code)
    block = _manual_block_decision(payload, actor, payload.reason or "")
    try:
        await apply_force(
            session, actor, task.code, payload.to, payload.reason or "", block_decision=block
        )
    except TransitionDenied as denied:
        raise ApiError(denied.status_code, denied.reason)
    return TransitionResult(applied=True)


@router.post("/{code}/resume", response_model=TransitionResult)
async def resume_view(
    code: str,
    payload: ResumeIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """«Снять блокировку» (0040): задача возвращается на этап, где её остановили;
    комментарий человека уходит агенту. Отказ правил (связь не закрыта) — 200
    applied=false с причиной."""
    from repository.models import TaskComment
    from usecase.task.decision import return_to_work

    task = await _load_task_or_404(session, code)
    if actor.user_type == "agent":  # type: ignore[attr-defined]
        raise ApiError(403, "Снять блокировку может только человек")
    note = payload.comment.strip()
    if note:
        session.add(TaskComment(task_id=task.id, author_id=actor.id, body=note[:4000]))
    outcome = await return_to_work(
        session, actor, task.code, comment=note[:300] or "Блокировка снята вручную"
    )
    if not outcome.get("applied"):
        await session.rollback()
        return TransitionResult(applied=False, reason=outcome.get("reason"))
    from infrastructure.wakeup import notify_daemon

    await notify_daemon(session, f"transition:{task.code}:{outcome.get('status')}")
    await session.commit()
    return TransitionResult(applied=True, status=outcome.get("status"))


@router.post("/{code}/revert-transition", response_model=RevertResult)
async def revert_transition_view(
    code: str,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Откат последнего перехода (AH-375): служебный undo мимо рёбер графа.
    404 — задача не найдена; 403 — актор не человек; отказы правил — 200
    applied=false с русской причиной. Логика — usecase/task/revert.py."""
    task = await _load_task_or_404(session, code)
    try:
        outcome = await revert_last_transition(session, actor, task.code)
    except TransitionDenied as denied:
        if denied.status_code == 403:
            raise ApiError(403, denied.reason)
        return RevertResult(applied=False, reason=denied.reason)
    except DomainError as err:
        # гонка «задача удалена после предзагрузки»: usecase не нашёл задачу
        # под with_for_update → контрактные 404 (как в golden card_view),
        # а не 400 глобальным обработчиком (ревью AH-375, A2)
        raise ApiError(404, err.message) from err
    return RevertResult(applied=outcome.applied, reason=outcome.reason, status=outcome.status)


@router.get("/{code}", response_model=TaskCardOut)
async def card_view(
    code: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    """Карточка: сборка в usecase/task/card_view (анализ 03.11.2026)."""
    from usecase.task.card_view import build_task_card

    try:
        return await build_task_card(session, code, actor)
    except DomainError as err:
        raise ApiError(404, err.message) from err
