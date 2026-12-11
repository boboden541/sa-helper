"""Попытка 2, исправленный якорь: S (момент протухания) = branch_write(T*)−15 —
центр победного окна веточного демона (его select на T*−2.2 пересекает порог
раньше старого select на T*+0.55). Фаза 1: два обновления пульса. Затем
заморозка на F = S−300 и наблюдение до закрытия очисткой.
RUN=8b8c8afe-a241-44cb-af78-ea4b65740585  baseline retry_count=1
"""
import asyncio, datetime as dt, uuid
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"
RUN = uuid.UUID("8b8c8afe-a241-44cb-af78-ea4b65740585")
FIX = uuid.UUID("2a3bcb67-1c48-4f6e-9e45-f62505c6f13f")
LOG = "observations.log"
ANCHOR = dt.datetime(2026, 12, 11, 18, 18, 14, 754000, tzinfo=dt.timezone.utc)  # веточная запись
K = 13
PERIOD = 30.055
TSTAR = ANCHOR + dt.timedelta(seconds=PERIOD * K)
S = TSTAR - dt.timedelta(seconds=15)
F = S - dt.timedelta(seconds=300)

def now(): return dt.datetime.now(dt.timezone.utc)
def fmt(x): return x.isoformat(timespec="milliseconds") if x else "None"

async def snap(conn, tag):
    r = await conn.fetchrow(
        """SELECT heartbeat_at, stopped_at, finished_at, outcome, reason_code
           FROM task_run WHERE id=$1""", RUN)
    dhb = await conn.fetchval("SELECT value FROM app_setting WHERE key='daemon:heartbeat'")
    paused = await conn.fetchval("SELECT value FROM app_setting WHERE key='daemon.paused'")
    line = (f"{tag} obs_ts={now().isoformat(timespec='milliseconds')} daemon_hb={dhb} "
            f"daemon_paused={paused} fix_hb={fmt(r['heartbeat_at'])} "
            f"stopped_at={fmt(r['stopped_at'])} finished_at={fmt(r['finished_at'])} "
            f"outcome={r['outcome']} reason_code={r['reason_code']}")
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")
    return r

async def main():
    conn = await asyncpg.connect(DSN)
    print(f"plan: F(freeze)={fmt(F)} S(stale)={fmt(S)} T*(branch write)={fmt(TSTAR)}", flush=True)
    with open(LOG, "a") as f:
        f.write(f"attempt2 plan freeze={fmt(F)} stale_moment={fmt(S)} branch_tick_write={fmt(TSTAR)}\n")
    # фаза 1: пульс живой (чужой владелец обновляет), 2 цикла
    for i in (1, 2):
        await asyncio.sleep(15)
        await conn.execute("UPDATE task_run SET heartbeat_at=now() WHERE id=$1", RUN)
        with open(LOG, "a") as f:
            f.write(f"attempt2 pulse-refresh-{i} obs_ts={now().isoformat(timespec='milliseconds')}\n")
        await snap(conn, f"attempt2-alive-{i}")
    # ждём заморозки
    while (F - now()).total_seconds() > 0:
        await asyncio.sleep(0.5)
    await conn.execute(
        "UPDATE task_run SET heartbeat_at=$1 WHERE id=$2 AND finished_at IS NULL", F, RUN)
    print(f"FREEZE at {fmt(now())}, fix_hb frozen to {fmt(F)}", flush=True)
    with open(LOG, "a") as f:
        f.write(f"attempt2 freeze executed obs_ts={fmt(now())} fix_hb={fmt(F)}\n")
    await snap(conn, "attempt2-t0-frozen")
    deadline = F + dt.timedelta(seconds=390)
    i = 0
    while now() < deadline:
        await asyncio.sleep(20)
        i += 1
        r = await snap(conn, f"attempt2-frozen-{i}")
        if r["finished_at"] is not None:
            t = await conn.fetchrow(
                "SELECT retry_count, reserved_by FROM task WHERE id=$1", FIX)
            c = await conn.fetch(
                "SELECT created_at, event_type, message FROM chronicle "
                "WHERE task_id=$1 AND created_at > now() - interval '15 minutes' "
                "ORDER BY created_at", FIX)
            lines = [f"ATTEMPT2-FINAL task retry_count={t['retry_count']} "
                     f"reserved_by={'NULL' if t['reserved_by'] is None else t['reserved_by']}"]
            lines += [f"  chronicle {row['created_at'].isoformat(timespec='milliseconds')} "
                      f"[{row['event_type']}] {row['message']}" for row in c]
            for ln in lines:
                print(ln, flush=True)
                with open(LOG, "a") as ff:
                    ff.write(ln + "\n")
            break
    await conn.close()

asyncio.run(main())
