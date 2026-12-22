"""MCP-инструмент resource_register (FNR_18 4.2.2): запись реестра qa_resource
созданного агентом ресурса; повторная регистрация обновляет (updated=true);
вне прогона — отказ; битые поля — текстом агенту, сессия продолжается."""

from __future__ import annotations

import sqlalchemy as sa

from daemon.runner.agent_runner import RunRequest
from daemon.runner.harness_server import harness_server
from daemon.runner.harness_tools import harness_tools_note
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


class _FakeSDK:
    @staticmethod
    def tool(name, description, schema):
        def deco(fn):
            fn.__tool_name__ = name
            return fn

        return deco

    @staticmethod
    def create_sdk_mcp_server(name, tools):
        return {"name": name, "tools": tools}


async def _register_cb(_test_db, code):
    maker = _maker(_test_db)
    async with maker() as s:
        task = (
            await s.execute(sa.text("SELECT id FROM task WHERE code=:c"), {"c": code})
        ).scalar_one()
        run_id = (
            await s.execute(
                sa.text("SELECT id FROM task_run WHERE task_id=:t LIMIT 1"), {"t": task}
            )
        ).scalar_one_or_none()
        if run_id is None:
            run_id = (
                await s.execute(
                    sa.text(
                        "INSERT INTO task_run (id, task_id, agent_id, status_key) "
                        "SELECT gen_random_uuid(), :t, id, 'in_progress' FROM \"user\" "
                        "WHERE name='Тестировщик' RETURNING id"
                    ),
                    {"t": task},
                )
            ).scalar_one()
            await s.commit()
        from repository.models import Task as TaskModel

        task_orm = await s.get(TaskModel, task)
        return Daemon(maker, runner=None)._resource_register_factory(task_orm, run_id)


def _tool(req: RunRequest):
    server = harness_server(_FakeSDK(), req)
    assert server is not None
    srv, names = server
    return next(t for t in srv["tools"] if t.__tool_name__ == "resource_register"), names


async def test_register_creates_and_updates(_test_db):
    agent_id, code = await _ready_task(_test_db)
    cb = await _register_cb(_test_db, code)
    req = RunRequest(task_code=code, context_md="c", resource_register=cb)
    tool, names = _tool(req)
    assert "resource_register" in names
    out = await tool({"kind": "database", "ref": "ah_qa_x1", "note": "проба"})
    payload = out["content"][0]["text"]
    assert '"ok": true' in payload and '"updated": false' in payload
    # повторная регистрация того же ресурса — обновление, дубля нет
    out2 = await tool({"kind": "database", "ref": "ah_qa_x1", "note": "проба-2"})
    assert '"updated": true' in out2["content"][0]["text"]
    async with _maker(_test_db)() as s:
        rows = (
            await s.execute(
                sa.text("SELECT note, count(*) FROM qa_resource WHERE ref='ah_qa_x1' GROUP BY note")
            )
        ).all()
    assert len(rows) == 1 and rows[0][0] == "проба-2"


async def test_register_rejects_bad_fields_without_crash(_test_db):
    agent_id, code = await _ready_task(_test_db)
    cb = await _register_cb(_test_db, code)
    req = RunRequest(task_code=code, context_md="c", resource_register=cb)
    tool, _ = _tool(req)
    # пустые поля — валидационный текст, не падение; сессия продолжается
    out = await tool({"kind": "", "ref": ""})
    assert "kind и ref обязательны" in out["content"][0]["text"]
    # недопустимый тип — отказ колбэка (CHECK БД) текстом агенту
    out2 = await tool({"kind": "spaceship", "ref": "x"})
    assert "не выполнен" in out2["content"][0]["text"]


async def test_register_unavailable_outside_run(_test_db):
    """Нет прогона (run_id=None) — отказ колбэка текстом агенту."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        task_orm = (
            await s.execute(sa.text("SELECT id FROM task WHERE code=:c"), {"c": code})
        ).scalar_one()
        from repository.models import Task as TaskModel

        task_orm = await s.get(TaskModel, task_orm)
        cb = Daemon(maker, runner=None)._resource_register_factory(task_orm, None)
    req = RunRequest(task_code=code, context_md="c", resource_register=cb)
    tool, _ = _tool(req)
    out = await tool({"kind": "image", "ref": "tag:1"})
    assert "только в прогоне" in out["content"][0]["text"]


async def test_hint_present_when_callback_attached():
    """Подсказка об инструменте попадает в промт только при подключённом колбэке."""
    with_cb = harness_tools_note(
        RunRequest(task_code="X", context_md="c", resource_register=lambda **k: None)
    )
    assert "resource_register" in with_cb
    without = harness_tools_note(RunRequest(task_code="X", context_md="c"))
    assert "resource_register" not in without
