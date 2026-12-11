"""Попытка 2 фикстуры: новый чужой прогон (attempt_no=2) на той же паркованной
задаче STP2-D-FIX. Базлайн: retry_count ДОЛЖЕН остаться 1 (попытка 2 не списывается).
"""
import asyncio, uuid
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"
ANALYST = "07e5ffd0-c44f-4351-b348-b13462bec832"
FIX = uuid.UUID("2a3bcb67-1c48-4f6e-9e45-f62505c6f13f")

async def main():
    conn = await asyncpg.connect(DSN)
    try:
        rid = str(uuid.uuid4())
        await conn.execute(
            """INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no,
                 started_at, heartbeat_at, stop_requested_at)
             VALUES ($1,$2,$3,'in_testing',2,
                     now(), now(), now() - interval '10 minutes')""",
            uuid.UUID(rid), FIX, uuid.UUID(ANALYST))
        s = await conn.fetchrow(
            """SELECT r.id, r.attempt_no, r.started_at, r.heartbeat_at, r.stop_requested_at,
                      r.stopped_at, r.finished_at, r.outcome, r.reason_code,
                      t.retry_count, t.reserved_by
               FROM task_run r JOIN task t ON t.id=r.task_id WHERE r.id=$1""", uuid.UUID(rid))
        for k in s.keys():
            print(f"  {k} = {s[k]}")
    finally:
        await conn.close()

asyncio.run(main())
