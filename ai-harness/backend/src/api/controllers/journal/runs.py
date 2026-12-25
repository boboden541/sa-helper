"""Очередь и прогоны: снапшот очереди, история прогонов, лог, перехват
(расщепление journal.py, B2; логика перехвата — в usecase/task/runs.py, B3)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from repository.models import User
from sqlalchemy.ext.asyncio import AsyncSession
from usecase.task import runs as runs_uc
from usecase.task.queue_snapshot import snapshot

from api._params import uuid_or_400
from api.controllers.journal._common import _400
from api.deps import get_actor, get_session
from api.middleware.errors import ApiError

router = APIRouter()


# ---------- очередь ----------


@router.get("/queue")
async def queue_view(
    session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    return await snapshot(session)


@router.get("/pipeline-health")
async def pipeline_health_view(
    hours: int = Query(default=24, ge=1, le=168),
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Здоровье конвейера за окно: токены/доля повторной работы, согласия,
    автопереходы, тревоги (вкладка «Очередь»)."""
    from usecase.task.pipeline_health import health

    return await health(session, hours)


# ---------- живые логи прогонов агента (решение владельца 26.10.2026) ----------


def _run_out(r, cutoff, retention_days: int) -> dict:
    import datetime as dt

    running = r.TaskRun.finished_at is None
    hb = r.TaskRun.heartbeat_at
    stale = (
        running and hb is not None and (dt.datetime.now(dt.timezone.utc) - hb).total_seconds() > 120
    )
    tr = r.TaskRun
    # строки лога пишутся до завершения прогона и живут retention_days после
    # записи — прогон, законченный раньше cutoff, строк иметь не может
    log_pruned = (tr.finished_at or tr.started_at) < cutoff
    return {
        "id": str(tr.id),
        "attempt": tr.attempt_no,
        "statusKey": tr.status_key,
        "running": running,
        "stale": stale,
        "outcome": tr.outcome,
        "agent": r.agent_name,
        "input": tr.input_tokens or 0,
        "output": tr.output_tokens or 0,
        "cache": tr.cache_tokens or 0,
        "tokens": (tr.input_tokens or 0) + (tr.output_tokens or 0) + (tr.cache_tokens or 0),
        "lastContextTokens": getattr(tr, "last_context_tokens", 0) or 0,
        "modelUsed": getattr(tr, "model_used", None) or "",
        "connectionName": getattr(tr, "connection_name", None) or "",
        "startedAt": tr.started_at.isoformat(),
        "heartbeatAt": hb.isoformat() if hb else None,
        "finishedAt": tr.finished_at.isoformat() if tr.finished_at else None,
        "logPruned": log_pruned,
        "logRetentionDays": retention_days,
    }


@router.get("/tasks/{code}/runs")
async def task_runs(
    code: str, session: AsyncSession = Depends(get_session), actor: User = Depends(get_actor)
):
    """История прогонов задачи (попытки, исходы, пульс) — панель «вкладка Агент»."""
    import datetime as dt

    import sqlalchemy as sa
    from repository.models import Task, TaskRun
    from usecase.settings.runlog import retention_days

    task = (
        await session.execute(sa.select(Task).where(Task.code == code.upper()))
    ).scalar_one_or_none()
    if task is None:
        raise ApiError(404, f"Задача {code} не найдена")
    days = await retention_days(session)
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    rows = (
        await session.execute(
            sa.select(TaskRun, User.name.label("agent_name"))
            .join(User, User.id == TaskRun.agent_id)
            .where(TaskRun.task_id == task.id)
            .order_by(TaskRun.started_at.desc())
            .limit(50)
        )
    ).all()
    return [_run_out(r, cutoff, days) for r in rows]


@router.get("/runs/{run_id}/log")
@_400
async def run_log(
    run_id: str,
    after: int = 0,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Строки лога прогона с номером больше `after` (фолбэк-поллинг для панели)."""
    import sqlalchemy as sa
    from repository.models import TaskRunLog

    # мусор в run_id — asyncpg DataError (500); теперь честный 400
    run_id = uuid_or_400(run_id, "Прогон")

    rows = (
        (
            await session.execute(
                sa.select(TaskRunLog)
                .where(TaskRunLog.run_id == run_id, TaskRunLog.seq > after)
                .order_by(TaskRunLog.seq)
                .limit(500)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "seq": r.seq,
                "kind": r.kind,
                "text": r.text,
                "data": r.data,
                "at": r.created_at.isoformat(),
            }
            for r in rows
        ],
        "last": rows[-1].seq if rows else after,
    }


@router.get("/runs/{run_id}/mix")
@_400
async def run_mix_view(
    run_id: str,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Состав работы прогона (B-5.6, 25.12.2026): доли чтения, правок, тестов,
    стендов, git и протокола по вызовам инструментов из лога прогона."""
    import sqlalchemy as sa
    from domain.model.run_mix import run_mix

    run_id = uuid_or_400(run_id, "Прогон")
    rows = (
        await session.execute(
            sa.text(
                "SELECT text, coalesce(data->'input'->>'command', '') FROM task_run_log "
                "WHERE run_id = :r AND kind = 'tool'"
            ),
            {"r": str(run_id)},
        )
    ).all()
    return run_mix([(str(t or ""), str(c or "")) for t, c in rows])


# FNR-21 FR-8.1: полный вывод обрезанного инструмента (spill-файл на диске)
_TUID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_OUTPUT_MAX_BYTES = 2_000_000


@router.get("/runs/{run_id}/outputs/{tool_use_id}")
@_400
async def run_output(
    run_id: str,
    tool_use_id: str,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Полный вывод инструмента, обрезанного трейнкатором (FR-8.1). Путь к
    файлу берётся из data строки task_run_log (клиент передаёт только id)."""
    from infrastructure.paths import host_to_container
    from repository.models import TaskRunLog
    from sqlalchemy import select as sa_select

    rid = uuid_or_400(run_id, "Прогон")
    if not _TUID_RE.fullmatch(tool_use_id):
        raise ApiError(400, "Некорректный идентификатор вызова инструмента")
    rows = (
        (
            await session.execute(
                sa_select(TaskRunLog)
                .where(TaskRunLog.run_id == rid, TaskRunLog.kind == "tool_result")
                .order_by(TaskRunLog.seq.desc())
                .limit(200)
            )
        )
        .scalars()
        .all()
    )
    path = None
    for r in rows:
        data = r.data if isinstance(r.data, dict) else {}
        if data.get("tool_use_id") == tool_use_id and data.get("full_output_path"):
            path = str(data["full_output_path"])
            break
    if not path:
        raise ApiError(404, "Вывод не найден в логе прогона")
    from pathlib import Path

    file = Path(host_to_container(path))
    if not file.is_file():
        raise ApiError(404, "Файл вывода недоступен")
    text = file.read_text(encoding="utf-8", errors="replace")[:_OUTPUT_MAX_BYTES]
    return Response(content=text, media_type="text/plain; charset=utf-8")


class InterruptIn(BaseModel):
    reason: str = Field(alias="reason")
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


@router.post("/tasks/{code}/interrupt")
@_400
async def task_interrupt(
    code: str,
    payload: InterruptIn,
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    """Перехват задачи у агента человеком (ФТ-ah-32): прогон помечается прерванным,
    резерв снимается; демон на следующем тике убивает процесс агента."""
    import sqlalchemy as sa
    from repository.models import Task

    task = (
        await session.execute(sa.select(Task).where(Task.code == code.upper()))
    ).scalar_one_or_none()
    if task is None:
        raise ApiError(404, f"Задача {code} не найдена")
    run = await runs_uc.interrupt(session, actor, task, payload.reason)
    return {"ok": True, "runId": str(run.id)}
