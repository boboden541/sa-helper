"""FNR-22 4.1.5 в демоне: на тестировании «проверено» без ссылки на результат —
расхождение (переход блокируется гейтом доказательств), со ссылкой на зелёную
пачку — подтверждено; на разработке правило не действует. Самопроверка агента
(verify_claims) видит то же, что демон проверит после отчёта."""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from repository.models import Task, TaskCheck, TaskClaim, User

from daemon.runner.agent_runner import RunReport, RunRequest
from daemon.runner.harness_tools import verify_claims_impl
from tests.daemon.test_heartbeat_retry import _maker, _ready_task
from tests.daemon.test_oracles_flow import (
    _cfg,
    _Daemon,
    _project_path,
    _reserve,
    _restore_project_path,
)


async def _green_batch(maker, code) -> str:
    async with maker() as s:
        tid = (await s.execute(sa.select(Task.id).where(Task.code == code))).scalar_one()
        batch = uuid.uuid4()
        s.add(
            TaskCheck(
                task_id=tid, batch_id=batch, origin="daemon", check="e2e", title="E2E", passed=True
            )
        )
        await s.commit()
    return f"check:{str(batch)[:8]}"


async def _claims_after_run(maker, daemon, code, agent_id, tmp_path, status, claims):
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        run_id = await _reserve(s, task, agent_id)
    report = RunReport(status="success", summary_md="этап", claims=claims)
    await daemon._after_run(task, agent, report, run_id, str(tmp_path), status, await _cfg(maker))
    async with maker() as s:
        rows = (
            await s.execute(
                sa.select(TaskClaim.text, TaskClaim.status).where(
                    TaskClaim.run_id == uuid.UUID(str(run_id))
                )
            )
        ).all()
    return dict(rows)


async def test_testing_stage_requires_result_reference(_test_db, tmp_path):
    agent_id, code = await _ready_task(_test_db, status="in_testing")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    (tmp_path / "report.md").write_text("стили совпадают\n", encoding="utf-8")
    async with maker() as s:
        old = await _project_path(s, tmp_path)
    try:
        ref = await _green_batch(maker, code)
        got = await _claims_after_run(
            maker,
            daemon,
            code,
            agent_id,
            tmp_path,
            "in_testing",
            [
                {"text": "сверка стилей выполнена: 0 расхождений", "evidence": ["report.md:1"]},
                {"text": "e2e пройдены", "evidence": [ref]},
            ],
        )
        assert got == {
            "сверка стилей выполнена: 0 расхождений": "mismatch",
            "e2e пройдены": "verified",
        }
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_work_stage_keeps_line_references(_test_db, tmp_path):
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    (tmp_path / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    async with maker() as s:
        old = await _project_path(s, tmp_path)
    try:
        got = await _claims_after_run(
            maker,
            daemon,
            code,
            agent_id,
            tmp_path,
            "in_progress",
            [{"text": "тест добавлен и пройден", "evidence": ["test_x.py:1"]}],
        )
        assert got == {"тест добавлен и пройден": "verified"}
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_self_check_tool_uses_resolver(_test_db, tmp_path):
    agent_id, code = await _ready_task(_test_db, status="in_testing")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    ref = await _green_batch(maker, code)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
    req = RunRequest(
        task_code=code,
        context_md="",
        cwd_path=str(tmp_path),
        resolve_records=daemon._resolve_records_factory(task, "acceptance"),
    )
    tool = verify_claims_impl(req)
    out = await tool(
        {
            "claims": [
                {"text": "e2e пройдены", "evidence": [ref]},
                {"text": "всё проверено", "evidence": []},
                {"text": "вид проверен", "evidence": ["nofile.md:1"]},
            ]
        }
    )
    payload = json.loads(out["content"][0]["text"])
    statuses = {r["text"]: r["status"] for r in payload["results"]}
    assert statuses == {
        "e2e пройдены": "verified",
        "всё проверено": "mismatch",
        "вид проверен": "mismatch",
    }
