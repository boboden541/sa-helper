"""Агенту назначаются инструменты реестра — и скиллы, и команды: этап конвейера
(/fnr-new-task, /validate-doc) — это команда, и в начале прогона она вызывается
так же, как скилл."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import ToolArtifact


async def test_agent_accepts_command_as_tool(client, session):
    session.add(
        ToolArtifact(
            kind="command",
            name="fnr-new-task",
            rel_path="commands/fnr-new-task.md",
            content_hash="0" * 64,
        )
    )
    await session.commit()
    agent_id = None
    try:
        res = await client.post(
            "/api/v1/agents",
            json={"name": "Тест-постановщик", "skills": ["fnr-new-task", "fnr-missing"]},
        )
        assert res.status_code == 400, res.text
        message = res.json()["message"]
        assert "fnr-missing" in message and "fnr-new-task" not in message

        res = await client.post(
            "/api/v1/agents", json={"name": "Тест-постановщик", "skills": ["fnr-new-task"]}
        )
        assert res.status_code == 200, res.text
        agent_id = res.json()["id"]
        agent = next(a for a in (await client.get("/api/v1/agents")).json() if a["id"] == agent_id)
        assert agent["skills"] == ["fnr-new-task"]
    finally:
        if agent_id:
            assert (await client.delete(f"/api/v1/agents/{agent_id}")).status_code == 200
        await session.execute(sa.delete(ToolArtifact).where(ToolArtifact.name == "fnr-new-task"))
        await session.commit()
