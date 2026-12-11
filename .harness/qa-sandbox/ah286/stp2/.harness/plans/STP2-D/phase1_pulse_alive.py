"""Фаза 1 «пульс живой»: 3 цикла — обновить heartbeat фикстуры (чужой владелец
жив) → пауза 25 с → срез наблюдений. Ожидание: тики идут, фаза B фикстуру
не трогает (stopped_at/finished_at NULL) при stop_requested_at просроченном.
"""
import asyncio, datetime as dt
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"
RUN = "2f9469ba-a15c-4199-8aac-69426e572b74"
LOG = "observations.log"

def ts(x):
    return x.isoformat() if x is not None else "None"

async def snapshot(conn, conn2, tag):
    run = await conn2.fetchrow(
        """SELECT heartbeat_at, stop_requested_at, stopped_at, finished_at, outcome
           FROM task_run WHERE id=$1""", uuid_run)
    dhb = await conn2.fetchval("SELECT value FROM app_setting WHERE key='daemon:heartbeat'")
    paused = await conn2.fetchval("SELECT value FROM app_setting WHERE key='daemon.paused'")
    line = (f"{tag} obs_ts={dt.datetime.now(dt.timezone.utc).isoformat()} "
            f"daemon_hb={dhb} daemon_paused={paused} "
            f"fix_hb={ts(run['heartbeat_at'])} stop_req={ts(run['stop_requested_at'])} "
            f"stopped_at={ts(run['stopped_at'])} finished_at={ts(run['finished_at'])} outcome={run['outcome']}")
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

asyncio_run = asyncio
uuid_run = asyncio_run.uuid.HTTP_REGEX if False else None
import uuid as uuid_mod
uuid_run = uuid_mod.UUID(RUN)

async def main():
    conn = await asyncpg.connect(DSN)
    for i in range(1, 4):
        await conn.execute("UPDATE task_run SET heartbeat_at=now() WHERE id=$1", uuid_run)
        print(f"--- pulse refresh #{i} at {dt.datetime.now(dt.timezone.utc).isoformat()}", flush=True)
        with open(LOG, "a") as f:
            f.write(f"pulse-refresh-{i} ts={dt.datetime.now(dt.timezone.utc).isoformat()}\n")
        await asyncio.sleep(25)
        await snapshot(conn, conn, f"after-refresh-{i}")
    await conn.close()

asyncio_run.run(main())
