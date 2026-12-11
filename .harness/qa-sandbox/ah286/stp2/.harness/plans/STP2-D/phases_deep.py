"""Глубокое измерение фаз тиков всех демонов (70 с, опрос 0.25 с):
- task_run.heartbeat_at реестровых прогонов = время _touch_active ДЕМОН-ВЛАДЕЛЬЦА:
  STP2-D-FGN (мой прогон) и AH-282 -> веточный демон; AH-286 -> compose (старый).
- app_setting daemon:heartbeat -> последняя запись любого тика (хвост тика).
"""
import asyncio, datetime as dt, uuid
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"
RUNS = {
    "branch?_stp2dfgn": "8ecae319-dc3d-4c8e-8237-c1d45ed0e820",
    "branch?_ah282": None,  # возьмём по коду задачи
    "compose?_ah286": None,
}

async def main():
    conn = await asyncpg.connect(DSN)
    ah282 = await conn.fetchval(
        "SELECT r.id FROM task_run r JOIN task t ON t.id=r.task_id "
        "WHERE t.code='AH-282' AND r.finished_at IS NULL")
    ah286 = await conn.fetchval(
        "SELECT r.id FROM task_run r JOIN task t ON t.id=r.task_id "
        "WHERE t.code='AH-286' AND r.finished_at IS NULL")
    ids = {"stp2dfgn": uuid.UUID("8ecae319-dc3d-4c8e-8237-c1d45ed0e820"),
           "ah282": ah282, "ah286": ah286}
    ids = {k: v for k, v in ids.items() if v}
    print("watching runs:", {k: str(v) for k, v in ids.items()}, flush=True)
    prev = {k: None for k in ids}
    prev_dhb = None
    t0 = dt.datetime.now(dt.timezone.utc)
    while (dt.datetime.now(dt.timezone.utc) - t0).total_seconds() < 70:
        rows = await conn.fetch(
            "SELECT id, heartbeat_at FROM task_run WHERE id = ANY($1::uuid[])", list(ids.values()))
        dhb = await conn.fetchval("SELECT value FROM app_setting WHERE key='daemon:heartbeat'")
        now = dt.datetime.now(dt.timezone.utc)
        for r in rows:
            k = next(kk for kk, vv in ids.items() if vv == r["id"])
            if prev[k] is not None and r["heartbeat_at"] != prev[k]:
                print(f"TOUCH {k} observed={now.isoformat(timespec='milliseconds')} "
                      f"hb_set_to={r['heartbeat_at'].isoformat(timespec='milliseconds')}", flush=True)
            prev[k] = r["heartbeat_at"]
        if prev_dhb is not None and dhb != prev_dhb:
            print(f"DHB-WRITE observed={now.isoformat(timespec='milliseconds')} value={dhb}", flush=True)
        prev_dhb = dhb
        await asyncio.sleep(0.25)
    await conn.close()

asyncio.run(main())
