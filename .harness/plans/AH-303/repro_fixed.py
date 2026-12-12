"""Validate the fix shape: reserve_task WITHOUT rolling back the caller's session."""

import asyncio
import datetime as dt
import os
import sys
import base64
import uuid

sys.path.insert(0, "/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-303/ai-harness/backend/src")
sys.path.insert(0, "/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-303/ai-harness")

os.environ["DATABASE_URL"] = "postgresql+asyncpg://harness:harness@host.docker.internal:5433/ah303_repro"
os.environ.setdefault(
    "AI_HARNESS_TOKEN_KEY", base64.b64encode(b"harness-test-token-key-32-bytes!").decode()
)

import sqlalchemy as sa  # noqa: E402
from repository.models import Task, TaskRun  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402


async def reserve_task_fixed(session, task_id, agent_id, status_key, attempt_no=1, mode="replacement"):
    """Candidate fix: no session.rollback() on the caller's session.
    - exclusive/replacement: rowcount != 1 -> nothing was written -> plain return None
    - parallel: SAVEPOINT around insert; IntegrityError -> savepoint rollback only
    """
    now = dt.datetime.now(dt.timezone.utc)
    if mode == "parallel":
        try:
            async with session.begin_nested():
                run = TaskRun(
                    task_id=task_id, agent_id=agent_id, status_key=status_key, attempt_no=attempt_no
                )
                session.add(run)
                await session.execute(
                    sa.update(Task)
                    .where(Task.id == task_id, Task.status_key == status_key)
                    .values(heartbeat_at=now)
                )
                await session.flush()
        except Exception:
            return None
        return str(run.id)
    result = await session.execute(
        sa.update(Task)
        .where(Task.id == task_id, Task.reserved_by.is_(None), Task.status_key == status_key)
        .values(reserved_by=agent_id, reserved_at=now, heartbeat_at=now)
    )
    if result.rowcount != 1:
        return None  # WITHOUT rollback
    run = TaskRun(task_id=task_id, agent_id=agent_id, status_key=status_key, attempt_no=attempt_no)
    session.add(run)
    await session.commit()
    return str(run.id)


async def main():
    URL = os.environ["DATABASE_URL"]
    eng = create_async_engine(URL)
    maker = async_sessionmaker(eng, expire_on_commit=False)
    async with maker() as s:
        row = (
            await s.execute(sa.text("SELECT id FROM task WHERE code='ZZR-1'"))
        ).scalar_one()
    task_id = str(row)
    async with maker() as s:
        agents = (
            await s.execute(
                sa.text("SELECT id FROM \"user\" WHERE user_type='agent' ORDER BY name")
            )
        ).scalars().all()
        agents = [str(a) for a in agents]

    # reset: release the reserve from the earlier repro
    async with maker() as s:
        await s.execute(
            sa.text("UPDATE task SET reserved_by=NULL, reserved_at=NULL WHERE id=:i"),
            {"i": task_id},
        )
        await s.execute(sa.text("DELETE FROM task_run WHERE task_id=:i"), {"i": task_id})
        await s.commit()

    # winner
    async with maker() as s_w:
        got = await reserve_task_fixed(s_w, task_id, agents[0], "in_progress")
        print("winner run:", got)

    # loser with FIX: no rollback of the shared session
    eng2 = create_async_engine(URL)
    maker2 = async_sessionmaker(eng2, expire_on_commit=False)
    async with maker2() as s_l:
        task_obj = (await s_l.execute(sa.select(Task).where(Task.id == task_id))).scalar_one()
        got2 = await reserve_task_fixed(s_l, task_id, agents[1], "in_progress")
        print("loser reserve (None expected):", got2)
        # session objects remain usable — what launch.py / later tick steps do
        print("task.code after lost race ->", task_obj.code)
        print("task.retry_count ->", task_obj.retry_count)
        print("task.id ->", str(task_obj.id))
        # the failed conditional UPDATE left no changes; nothing dirty to flush
        await s_l.rollback()  # normal end-of-step cleanup by the CALLER, fine
        print("OK: no MissingGreenlet")

    # parallel branch: IntegrityError path must not poison the session either
    async with maker2() as s_p:
        t2 = (await s_p.execute(sa.select(Task).where(Task.code == "ZZR-1"))).scalar_one()
        r1 = await reserve_task_fixed(s_p, str(t2.id), agents[0], "in_progress", mode="parallel")
        print("parallel first run:", r1)
        r2 = await reserve_task_fixed(s_p, str(t2.id), agents[1], "in_progress", mode="parallel")
        print("parallel duplicate agent? different agent ->", r2)
        # same agent twice -> uq_task_run_active violation inside savepoint
        r3 = await reserve_task_fixed(s_p, str(t2.id), agents[0], "in_progress", mode="parallel")
        print("parallel same-agent result (None expected):", r3)
        print("parallel session still usable, task.id ->", str(t2.id))
    await eng.dispose()
    await eng2.dispose()
    print("FIX VALIDATED")


asyncio.run(main())
