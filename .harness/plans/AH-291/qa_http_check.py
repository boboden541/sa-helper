# /tmp/qa_ah291_http_check.py — независимая проверка AH-291 на HTTP-уровне
# (СТ FNR_17 §4.5.3): реальный маршрут, статус-коды, JSON-состав ответа.
# Запуск из каталога ai-harness/: PYTHONPATH=backend/src python /tmp/qa_ah291_http_check.py
import asyncio
import base64
import os

TEST_URL = "postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test"
ADMIN_URL = "postgresql://harness:harness@host.docker.internal:5433/ai_harness"
os.environ["TEST_DATABASE_URL"] = TEST_URL
os.environ["DATABASE_URL"] = TEST_URL
os.environ.setdefault(
    "AI_HARNESS_TOKEN_KEY",
    base64.b64encode(b"harness-test-token-key-32-bytes!").decode(),
)


async def setup_db():
    """Поднимает БД как conftest: drop/create + alembic head + seed."""
    import asyncpg

    admin = await asyncpg.connect(ADMIN_URL)
    await admin.execute('DROP DATABASE IF EXISTS "ai_harness_test"')
    await admin.execute('CREATE DATABASE "ai_harness_test"')
    await admin.close()
    from alembic import command
    from alembic.config import Config

    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    from db.seeds.seed_dev import seed

    await seed()


async def main():
    await setup_db()
    from httpx import ASGITransport, AsyncClient
    from main import app
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(TEST_URL)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # задача через HTTP (актор — первый человек, dev-режим без куки)
        r = await c.post(
            "/api/v1/tasks",
            json={
                "projectId": "AH",
                "type": "common_task",
                "title": "QA AH-291 handoff",
                "priority": "medium",
                "authorTag": "by_human",
            },
        )
        assert r.status_code == 200, r.text
        code = r.json()["code"]
        print("task:", code)

        # handoff-записи вставляет демон мимо API — повторяем его способ (ORM,
        # как daemon/scheduler/handoff.py): сначала v2, затем v1 (обратный порядок)
        from repository.models import Task, TaskArtifact, User

        async with maker() as s:
            task = (await s.execute(select(Task).where(Task.code == code))).scalar_one()
            actor = (await s.execute(select(User).where(User.name == "Алексей"))).scalar_one()
            s.add(TaskArtifact(task_id=task.id, kind="handoff", version=2,
                               body_md="Вторая передача", created_by=actor.id))
            await s.commit()
            s.add(TaskArtifact(task_id=task.id, kind="handoff", version=1,
                               body_md="Первая передача", created_by=actor.id))
            await s.commit()

        # AC-4.5.3.1: GET handoff — обе версии по возрастанию, состав прежний
        r = await c.get(f"/api/v1/tasks/{code}/artifacts/handoff")
        vs = r.json()["versions"]
        print("AC-1:", r.status_code, [v["version"] for v in vs],
              [v["bodyMd"] for v in vs], "keys:", sorted(vs[0].keys()))

        # AC-4.5.3.5: POST handoff — 400, записи в БД не появляется
        r = await c.post(f"/api/v1/tasks/{code}/artifacts/handoff",
                         json={"bodyMd": "ручная передача"})
        print("AC-5 POST handoff:", r.status_code, r.json()["message"])
        r = await c.get(f"/api/v1/tasks/{code}/artifacts/handoff")
        print("AC-5 handoff after rejected POST:", [v["version"] for v in r.json()["versions"]])

        # порядок «вид → задача» (400 раньше 404): POST handoff на несуществующей
        r = await c.post("/api/v1/tasks/ZZ9999/artifacts/handoff", json={"bodyMd": "x"})
        print("ORDER POST ZZ9999:", r.status_code, r.json()["message"])

        # AC-4.5.3.3: GET неизвестного вида — 400
        r = await c.get(f"/api/v1/tasks/{code}/artifacts/handoff_note")
        print("AC-3 GET unknown kind:", r.status_code, r.json()["message"])

        # AC-4.5.3.4: GET handoff несуществующей задачи — 404
        r = await c.get("/api/v1/tasks/ZZ9999/artifacts/handoff")
        print("AC-4 GET ZZ9999:", r.status_code, r.json()["message"])

        # AC-4.5.3.5: прежние виды — как раньше (версия max+1)
        for kind in ("dev_report", "review_report", "qa_report"):
            r = await c.post(f"/api/v1/tasks/{code}/artifacts/{kind}",
                             json={"bodyMd": f"{kind} v1"})
            print("AC-5 POST", kind, "->", r.status_code, r.json())
        r = await c.post(f"/api/v1/tasks/{code}/artifacts/dev_report",
                         json={"bodyMd": "dev_report v2"})
        print("AC-5 POST dev_report again ->", r.status_code, r.json())
        r = await c.get(f"/api/v1/tasks/{code}/artifacts/dev_report")
        print("AC-5 GET dev_report:", [v["version"] for v in r.json()["versions"]],
              [v["bodyMd"] for v in r.json()["versions"]])
        # POST неизвестного вида — прежнее 400
        r = await c.post(f"/api/v1/tasks/{code}/artifacts/dev_report_v2",
                         json={"bodyMd": "x"})
        print("AC-3 POST unknown kind:", r.status_code, r.json()["message"])
        # изоляция видов: GET qa_report отдаёт только qa_report (handoff не протекает)
        r = await c.get(f"/api/v1/tasks/{code}/artifacts/qa_report")
        print("ISOLATION GET qa_report:", [v["version"] for v in r.json()["versions"]])

        # AC-4.5.3.2: задача без handoff — 200 и пустой перечень
        r = await c.post(
            "/api/v1/tasks",
            json={
                "projectId": "AH",
                "type": "common_task",
                "title": "Без handoff",
                "priority": "medium",
                "authorTag": "by_human",
            },
        )
        code2 = r.json()["code"]
        r = await c.get(f"/api/v1/tasks/{code2}/artifacts/handoff")
        print("AC-2 GET empty:", r.status_code, r.json())

    await engine.dispose()


asyncio.run(main())
