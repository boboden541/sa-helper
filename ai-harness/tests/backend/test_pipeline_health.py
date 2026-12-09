"""Здоровье конвейера: агрегаты по прогонам, согласиям и автопереходам."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task, TaskRun

from usecase.task.pipeline_health import health


async def test_pipeline_health_aggregates(client, _test_db, actor_id):
    from usecase.task.create_task import CreateTaskInput, create_task

    async with __import__("database").get_sessionmaker()() as s:
        actor = await s.get(__import__("repository.models", fromlist=["User"]).User, actor_id)
        created = await create_task(
            s,
            actor,
            CreateTaskInput(
                project_mnemonic="AH",
                type_key="common_task",
                title="Задача здоровья конвейера",
                priority="low",
                author_tag="by_human",
            ),
        )
        task = (await s.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()
        agent = actor
        s.add(
            TaskRun(
                task_id=task.id,
                agent_id=agent.id,
                status_key="in_progress",
                outcome="success",
                finished_at=__import__("sqlalchemy").func.now(),
                input_tokens=100,
                output_tokens=10,
                cache_tokens=1000,
            )
        )
        s.add(
            TaskRun(
                task_id=task.id,
                agent_id=agent.id,
                status_key="in_progress",
                outcome="failed",
                reason_code="no_report",
                finished_at=__import__("sqlalchemy").func.now(),
                input_tokens=500,
                output_tokens=50,
                cache_tokens=5000,
            )
        )
        await s.commit()
    r = await client.get("/api/v1/pipeline-health?hours=24")
    assert r.status_code == 200
    data = r.json()
    assert data["runs"]["total"] >= 2
    assert data["runs"]["failed"] >= 1
    assert data["tokens"]["total"] >= 1110
    assert isinstance(data["alerts"], list)
