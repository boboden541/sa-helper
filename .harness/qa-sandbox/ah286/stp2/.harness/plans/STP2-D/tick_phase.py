"""Измерение фаз тиков демонов: daemon:heartbeat перезаписывается КАЖДЫМ тиком
каждого демона (последний писатель побеждает). Сэмплирую 1 Гц 40 с — прыжки
значения = концы тиков; разделяю по времени на старте прыжка."""
import asyncio, datetime as dt
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"

async def main():
    conn = await asyncpg.connect(DSN)
    prev = None
    jumps = []
    t0 = dt.datetime.now(dt.timezone.utc)
    while (dt.datetime.now(dt.timezone.utc) - t0).total_seconds() < 40:
        v = await conn.fetchval("SELECT value FROM app_setting WHERE key='daemon:heartbeat'")
        now = dt.datetime.now(dt.timezone.utc)
        if prev is not None and v != prev:
            jumps.append((now.isoformat(timespec="milliseconds"), v))
            print(f"JUMP observed_at={now.isoformat(timespec='milliseconds')} new_value={v}", flush=True)
        prev = v
        await asyncio.sleep(0.8)
    await conn.close()
    print("--- phase summary ---")
    for j_isotime, val in jumps:
        print(j_isotime, "<-", val)

asyncio.run(main())
