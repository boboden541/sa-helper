"""Фикстура STP2-D-FGN: паркованная задача STP2-D-FIX (status zaversheno —
нет назначения в матрице common_task, демон её не запускает и не автоблокирует)
+ чужой прогон агента Аналитик (не-чат) со стоп-запросом, просроченным на 10 мин.
Идемпотентность: повторный запуск перезаписывает только АКТИВНЫЙ прогон фикстуры.
"""
import asyncio, uuid
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"
ANALYST = "07e5ffd0-c44f-4351-b348-b13462bec832"  # Аналитик, is_chat_bot=false
TESTER = "a9541cea-8ed6-4d88-809d-0d7dcc25a7a7"   # Тестировщик (автор фикстуры)

async def main():
    conn = await asyncpg.connect(DSN)
    try:
        row = await conn.fetchrow(
            "SELECT project_id, task_type_id, flow_version_id FROM task WHERE code='STP2-D-FGN'")
        exist = await conn.fetchval("SELECT id FROM task WHERE code='STP2-D-FIX'")
        if exist is None:
            tid = str(uuid.uuid4())
            await conn.execute(
                """INSERT INTO task (id, project_id, code, task_type_id, title, description_md,
                     status_key, flow_version_id, priority, author_id, reserved_by, reserved_at,
                     heartbeat_at, created_at, updated_at)
                 VALUES ($1,$2,'STP2-D-FIX',$3,$4,$5,'zaversheno',$6,'low',$7,$8,now(),now(),now(),now())""",
                uuid.UUID(tid), row["project_id"], row["task_type_id"],
                "Фикстура STP2-D-FGN: чужой прогон со стоп-запросом",
                "Паркованная синтетическая задача-носитель чужого прогона для репродукции "
                "правила 11 СТ 4.3.1 (STP2-D-FGN). Прогон в реестре демона отсутствует; "
                "стоп-запрос просрочен; закрывается только очисткой по потере пульса. "
                "Статус zaversheno выбран, чтобы демон не запускал и не автоблокировал задачу.",
                row["flow_version_id"], TESTER, ANALYST)
            print("task created:", tid)
        else:
            tid = str(exist)
            print("task exists:", tid)
        # чужой прогон: не в реестре ни одного демона (прямая INSERT)
        rid = str(uuid.uuid4())
        await conn.execute(
            """INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no,
                 started_at, heartbeat_at, stop_requested_at)
             VALUES ($1,$2,$3,'in_testing',1,
                     now(), now(), now() - interval '10 minutes')""",
            uuid.UUID(rid), uuid.UUID(tid), uuid.UUID(ANALYST))
        print("run created:", rid)
        snap = await conn.fetchrow(
            """SELECT t.code, r.id, r.started_at, r.heartbeat_at, r.stop_requested_at,
                      r.stopped_at, r.finished_at, r.outcome, r.reason_code,
                      t.status_key AS task_status, t.reserved_by, t.retry_count
               FROM task_run r JOIN task t ON t.id=r.task_id WHERE r.id=$1""", uuid.UUID(rid))
        for k in snap.keys():
            print(f"  {k} = {snap[k]}")
    finally:
        await conn.close()

asyncio.run(main())
