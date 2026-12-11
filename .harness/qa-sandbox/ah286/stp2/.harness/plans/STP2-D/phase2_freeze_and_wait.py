"""Фаза 1b+2: заморозка пульса фикстуры на F = T*−301.2 (T* — планируемое
время записи daemon:heartbeat веточным демоном; порог 300 с первым пересекает
ЕГО выборка очистки). Наблюдение каждые 20 с до закрытия прогона очисткой.
Ожидание: до F+300 ничего не происходит (прогон чужой, очистка молчит —
доказательство отсутствия в реестре), в ~F+302 веточный демон закрывает прогон:
interrupted/paused, stopped_at=момент закрытия, attempt не списан.
"""
import asyncio, datetime as dt, uuid
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"
RUN = uuid.UUID("2f9469ba-a15c-4199-8aac-69426e572b74")
LOG = "observations.log"
BRANCH_WRITE0 = dt.datetime(2026, 12, 11, 18, 10, 13, 905000, tzinfo=dt.timezone.utc)
PERIOD = 30.055

def now(): return dt.datetime.now(dt.timezone.utc)

async def snap(conn, tag):
    r = await conn.fetchrow(
        """SELECT heartbeat_at, stop_requested_at, stopped_at, finished_at, outcome, reason_code
           FROM task_run WHERE id=$1""", RUN)
    dhb = await conn.fetchval("SELECT value FROM app_setting WHERE key='daemon:heartbeat'")
    paused = await conn.fetchval("SELECT value FROM app_setting WHERE key='daemon.paused'")
    line = (f"{tag} obs_ts={now().isoformat(timespec='milliseconds')} daemon_hb={dhb} "
            f"daemon_paused={paused} fix_hb={r['heartbeat_at'].isoformat(timespec='milliseconds')} "
            f"stopped_at={r['stopped_at'].isoformat(timespec='milliseconds') if r['stopped_at'] else 'None'} "
            f"finished_at={r['finished_at'].isoformat(timespec='milliseconds') if r['finished_at'] else 'None'} "
            f"outcome={r['outcome']} reason_code={r['reason_code']}")
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")
    return r

async def main():
    conn = await asyncpg.connect(DSN)
    n = now()
    k = 1
    while True:
        tstar = BRANCH_WRITE0 + dt.timedelta(seconds=PERIOD * k)
        if (tstar - dt.timedelta(seconds=301.2) - n).total_seconds() >= 10:
            break
        k += 1
    F = tstar - dt.timedelta(seconds=301.2)
    print(f"plan: freeze_at={F.isoformat(timespec='milliseconds')} "
          f"target_branch_tick={tstar.isoformat(timespec='milliseconds')} (k={k})", flush=True)
    with open(LOG, "a") as f:
        f.write(f"plan freeze_at={F.isoformat(timespec='milliseconds')} "
                f"target_branch_tick={tstar.isoformat(timespec='milliseconds')}\n")
    # ждём момента заморозки
    while (F - now()).total_seconds() > 0:
        await asyncio.sleep(0.5)
    await conn.execute(
        "UPDATE task_run SET heartbeat_at=$1 WHERE id=$2 AND finished_at IS NULL", F, RUN)
    print(f"FREEZE done at {now().isoformat(timespec='milliseconds')}", flush=True)
    with open(LOG, "a") as f:
        f.write(f"freeze executed obs_ts={now().isoformat(timespec='milliseconds')} "
                f"fix_hb_frozen={F.isoformat(timespec='milliseconds')}\n")
    await snap(conn, "t0-frozen")
    deadline = F + dt.timedelta(seconds=420)
    i = 0
    while now() < deadline:
        await asyncio.sleep(20)
        i += 1
        r = await snap(conn, f"frozen-{i}")
        if r["finished_at"] is not None:
            # финальная сверка с задачей
            t = await conn.fetchrow(
                """SELECT retry_count, reserved_by FROM task WHERE id=(
                     SELECT task_id FROM task_run WHERE id=$1)""", RUN)
            line = (f"FINAL task retry_count={t['retry_count']} "
                    f"reserved_by={'NULL' if t['reserved_by'] is None else t['reserved_by']}")
            print(line, flush=True)
            with open(LOG, "a") as f:
                f.write(line + "\n")
            break
    await conn.close()

asyncio.run(main())
