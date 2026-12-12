"""Repro AH-303: reserve_task loses the race -> session.rollback() on the SHARED
tick session -> all ORM instances of that session EXPIRE -> later sync attribute
access (launch.py loop and later tick steps) triggers refresh IO outside
greenlet -> MissingGreenlet."""

import asyncio
import os
import sys
import base64

sys.path.insert(0, "/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-303/ai-harness/backend/src")
sys.path.insert(0, "/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-303/ai-harness")

REPRO_DSN = "postgresql://harness:harness@host.docker.internal:5433/ah303_repro"
os.environ["DATABASE_URL"] = "postgresql+asyncpg://harness:harness@host.docker.internal:5433/ah303_repro"
os.environ.setdefault(
    "AI_HARNESS_TOKEN_KEY", base64.b64encode(b"harness-test-token-key-32-bytes!").decode()
)

import sqlalchemy as sa  # noqa: E402
from repository.models import Task, User  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from daemon.runner.reservation import reserve_task  # noqa: E402


async def main():
    URL = os.environ["DATABASE_URL"]
    eng = create_async_engine(URL)
    maker = async_sessionmaker(eng, expire_on_commit=False)  # as in database.init_engine

    # fixture: task in_progress in project AH + two agents
    async with maker() as s:
        from db.seeds.seed_dev import seed  # noqa

    async with maker() as s:
        rows = await s.execute(sa.text("SELECT count(*) FROM task"))
        print("tasks in scratch db:", rows.scalar_one())
        await s.execute(
            sa.text(
                "INSERT INTO project (id, name, mnemonic, path) "
                "VALUES (gen_random_uuid(), 'P', 'ZZR', '/tmp') ON CONFLICT (mnemonic) DO NOTHING"
            )
        )
        # идемпотентно: при повторном прогоне задача ZZR-1 уже есть
        tid = (
            await s.execute(
                sa.text("SELECT id FROM task WHERE code='ZZR-1'")
            )
        ).scalar_one_or_none()
        if tid is None:
            tid = (
                await s.execute(
                    sa.text(
                        "INSERT INTO task (id, project_id, code, task_type_id, title, "
                        "description_md, status_key, flow_version_id, priority, author_id) "
                        "SELECT gen_random_uuid(), p.id, 'ZZR-1', tt.id, 'T', '', 'in_progress', "
                        "fv.id, 'medium', u.id FROM project p, task_type tt, flow_version fv, "
                        "\"user\" u WHERE p.mnemonic='ZZR' AND tt.key='common_task' "
                        "AND fv.task_type_id=tt.id AND fv.is_current AND fv.is_published "
                        "AND u.name='Алексей' RETURNING id"
                    )
                )
            ).scalar_one()
        # сброс резерва прошлых прогонов — гонка должна разыграться заново
        await s.execute(
            sa.text("UPDATE task SET reserved_by=NULL, reserved_at=NULL WHERE code='ZZR-1'")
        )
        await s.execute(sa.text("DELETE FROM task_run WHERE task_id=:i"), {"i": str(tid)})
        for name in ("Разработчик", "Тестировщик"):
            await s.execute(
                sa.text(
                    "INSERT INTO assignment (id, task_type_id, status_key, user_id, mode) "
                    "SELECT gen_random_uuid(), tt.id, 'in_progress', u.id, 'replacement' "
                    "FROM task_type tt, \"user\" u WHERE tt.key='common_task' AND u.name=:n "
                    "ON CONFLICT DO NOTHING"
                ),
                {"n": name},
            )
        await s.commit()
        task_id = str(tid)

    agents = None
    async with maker() as s:
        agents = (
            await s.execute(
                sa.text("SELECT id FROM \"user\" WHERE name IN ('Разработчик','Тестировщик') "
                        "AND user_type='agent' ORDER BY name")
            )
        ).scalars().all()
        agents = [str(a) for a in agents]
    print("agents:", agents)

    # 1) winner daemon takes the exclusive reserve (committed)
    async with maker() as s_w:
        got = await reserve_task(s_w, task_id, agents[0], "in_progress", mode="exclusive")
        print("winner run:", got)

    # 2) loser daemon: tick session loads task objects, then reserve_task loses
    eng2 = create_async_engine(URL)
    maker2 = async_sessionmaker(eng2, expire_on_commit=False)
    async with maker2() as s_l:
        task_obj = (
            await s_l.execute(sa.select(Task).where(Task.id == task_id))
        ).scalar_one()
        print("loser loaded task, code =", task_obj.code)  # ok while loaded
        got2 = await reserve_task(s_l, task_id, agents[1], "in_progress", mode="exclusive")
        print("loser reserve result (None expected):", got2)
        # 3) tick continues using ORM objects loaded BEFORE the rollback
        try:
            print("task.id after rollback ->", str(task_obj.id))
            print("task.retry_count ->", task_obj.retry_count)
            print("NO MISSINGGREENLET: repro failed")
        except Exception as e:
            print(f"CRASH TYPE: {type(e).__module__}.{type(e).__name__}")
            print("message:", str(e)[:160])
    await eng.dispose()
    await eng2.dispose()


asyncio.run(main())
