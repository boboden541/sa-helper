"""Эндпоинт GET /runs/{id}/outputs/{tool_use_id} (FNR-21 FR-8.1): путь spill-
файла берётся из data строки лога; 404 на отсутствующую строку или файл,
400 на мусор в идентификаторах. В тестах host_to_container тождественен
(HARNESS_* не заданы) — файл читается по сохранённому пути."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from api.controllers.journal.runs import run_output
from api.middleware.errors import ApiError
from repository.models import TaskRun, TaskRunLog


async def _make_run(session):
    task_row = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-OUT', t.id, 'Т', '', 'todo', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    agent = (
        await session.execute(sa.text("SELECT id FROM \"user\" WHERE name='Алексей' LIMIT 1"))
    ).scalar_one()
    run = TaskRun(task_id=task_row, agent_id=agent, status_key="executing", session_id="out-1")
    session.add(run)
    await session.flush()
    return run


async def test_run_output_serves_spill_file(session, tmp_path):
    run = await _make_run(session)
    full = tmp_path / "host" / ".harness" / "run-outputs" / str(run.id) / "toolu_1.log"
    full.parent.mkdir(parents=True)
    full.write_text("ПОЛНЫЙ ВЫВОД", encoding="utf-8")
    session.add(
        TaskRunLog(run_id=run.id, seq=1, kind="tool", text="Bash", data={"tool_use_id": "toolu_1"})
    )
    session.add(
        TaskRunLog(
            run_id=run.id,
            seq=2,
            kind="tool_result",
            text="обрезано…",
            data={
                "tool_use_id": "toolu_1",
                "truncated": True,
                "original_chars": 99999,
                "full_output_path": str(full),
            },
        )
    )
    await session.commit()

    resp = await run_output(run_id=str(run.id), tool_use_id="toolu_1", session=session, actor=None)
    assert resp.body == "ПОЛНЫЙ ВЫВОД".encode()
    assert resp.media_type == "text/plain; charset=utf-8"


async def test_run_output_unknown_tool_use(session):
    run = await _make_run(session)
    with pytest.raises(ApiError) as err:
        await run_output(
            run_id=str(run.id), tool_use_id="toolu_absent", session=session, actor=None
        )
    assert err.value.status_code == 404


async def test_run_output_missing_file(session, tmp_path):
    run = await _make_run(session)
    gone = str(tmp_path / "nowhere.log")
    session.add(
        TaskRunLog(
            run_id=run.id,
            seq=1,
            kind="tool_result",
            text="…",
            data={"tool_use_id": "toolu_2", "full_output_path": gone},
        )
    )
    await session.commit()
    with pytest.raises(ApiError) as err:
        await run_output(run_id=str(run.id), tool_use_id="toolu_2", session=session, actor=None)
    assert err.value.status_code == 404


async def test_run_output_bad_ids(session):
    with pytest.raises(ApiError) as err:
        await run_output(run_id="not-a-uuid", tool_use_id="toolu_1", session=session, actor=None)
    assert err.value.status_code == 400
    with pytest.raises(ApiError) as err:
        await run_output(
            run_id=str(__import__("uuid").uuid4()),
            tool_use_id="../etc/passwd",
            session=session,
            actor=None,
        )
    assert err.value.status_code == 400
