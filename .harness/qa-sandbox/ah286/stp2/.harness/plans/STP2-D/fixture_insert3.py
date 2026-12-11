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
             VALUES ($1,$2,$3,'in_testing',3, now(), now(), now() - interval '10 minutes')""",
            uuid.UUID(rid), FIX, uuid.UUID(ANALYST))
        s = await conn.fetchrow(
            """SELECT r.id, r.attempt_no, r.started_at, r.stop_requested_at,
                      t.retry_count FROM task_run r JOIN task t ON t.id=r.task_id WHERE r.id=$1""",
            uuid.UUID(rid))
        print(f"run3={s['id']} attempt={s['attempt_no']} started={s['started_at']} "
              f"stop_req={s['stop_requested_at']} retry_baseline={s['retry_count']}")
    finally:
        await conn.close()
asyncio.run(main())
