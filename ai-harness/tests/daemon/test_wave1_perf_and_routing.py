"""Волна 1 FNR-21: пакетный буфер лога (FR-9.1), in-memory кэш stop_requested (FR-9.2),
idle-таймаут хода (FR-6.4), ролевая маршрутизация моделей (FR-7), per-project Auto Mode
и глобальный API `/api/v1/command-policy-mode` (FR-4)."""

from __future__ import annotations

import asyncio
import base64
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from repository.models import AgentProfile, Project, Task, TaskType, User
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.runner.agent_runner import ClaudeCodeRunner, RunReport, RunRequest
from daemon.runner.reservation import reserve_task
from daemon.scheduler.log_buffer import RunLogBuffer
from daemon.scheduler.scheduler import Daemon


@pytest.fixture
def token_key(monkeypatch):
    monkeypatch.setenv("AI_HARNESS_TOKEN_KEY", base64.b64encode(b"w" * 32).decode())
    from config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --- FR-9.1: RunLogBuffer ---------------------------------------------------


async def test_run_log_buffer_batches_and_flushes_on_critical():
    commits: list[list[tuple[int, str]]] = []

    class FakeSession:
        def __init__(self) -> None:
            self.rows = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def add_all(self, items):
            self.rows.extend(items)

        async def commit(self):
            commits.append([(r.seq, r.kind) for r in self.rows])

    buf = RunLogBuffer(FakeSession, uuid.uuid4(), flush_interval=60.0, batch_size=3)
    await buf.append("thinking", text="шаг 1")
    await buf.append("tool", text="Read")
    assert commits == [], "мелкие события буферизуются до batch_size"

    # 3-е событие добивает batch_size → 1 пакетный COMMIT
    await buf.append("tool_result", text="ok")
    assert len(commits) == 1
    assert commits[0] == [(1, "thinking"), (2, "tool"), (3, "tool_result")]

    # критичное событие сбрасывает буфер немедленно
    await buf.append("thinking", text="шаг 2")
    assert len(commits) == 1
    await buf.append("policy", text="auto_mode: allowed")
    assert len(commits) == 2
    assert commits[1] == [(4, "thinking"), (5, "policy")]

    # финальный flush добивает хвост
    await buf.append("thinking", text="хвост")
    assert len(commits) == 2
    await buf.flush()
    assert len(commits) == 3
    assert commits[2] == [(6, "thinking")]


# --- FR-9.2: in-memory кэш stop_requested -----------------------------------


async def test_stop_requested_cache_skips_db_when_ready():
    db_calls = 0

    class BoomMaker:
        def __call__(self):
            nonlocal db_calls
            db_calls += 1
            raise AssertionError("БД не должна опрашиваться при прогретом кэше")

    daemon = Daemon(BoomMaker(), runner=SimpleNamespace())
    run_id = uuid.uuid4()
    daemon._stop_cache_ready = True

    check = daemon._stop_requested_factory(run_id)
    assert await check() is False
    daemon._stop_requested_runs.add(str(run_id))
    assert await check() is True
    assert db_calls == 0


# --- FR-6.4: turn_idle timeout ----------------------------------------------


async def test_turn_idle_timeout_triggers_clean_failure(tmp_path):
    from dataclasses import dataclass

    @dataclass
    class FakeOpts:
        cwd: str | None = None
        allowed_tools: list[str] | None = None
        permission_mode: str | None = None
        max_turns: int | None = None
        model: str | None = None
        mcp_servers: dict | None = None
        setting_sources: list[str] | None = None
        resume: str | None = None
        hooks: dict | None = None
        env: dict | None = None

    class HangingAfterInitSDK:
        ClaudeAgentOptions = FakeOpts

        async def query(self, *, prompt, options):
            yield SimpleNamespace(subtype="init", data={"session_id": "s-idle", "model": "m"})
            await asyncio.sleep(30)

    events: list[tuple[str, str | None]] = []

    async def on_event(kind: str, text: str | None, data: dict | None):
        events.append((kind, text))

    runner = ClaudeCodeRunner(sdk_module=HangingAfterInitSDK())
    req = RunRequest(
        task_code="AH-IDLE",
        context_md="ctx",
        persona="Dev",
        cwd_path=str(tmp_path),
        timeouts={"start": 5, "work": 30, "turn_idle": 0.08},
        on_event=on_event,
    )
    report = await runner.run(req)
    assert report.status == "failed"
    # 25.12.2026: тишина модели — свой код, попытку не тратит (ATTEMPT_FREE_OUTCOMES)
    assert report.outcome_code == "timeout_idle"
    assert "ожидание ответа модели" in report.summary_md
    assert ("system", "timeout: turn_idle") in events


async def test_turn_idle_after_accepted_report_keeps_report(tmp_path):
    """21–25.12: 4 прогона (17.5M) сдали отчёт, модель зависла на «финальной
    фразе», turn_idle сжигал принятый отчёт — этап повторялся заново."""
    from dataclasses import dataclass

    @dataclass
    class FakeOpts:
        cwd: str | None = None
        max_turns: int | None = None
        hooks: dict | None = None
        env: dict | None = None

    accepted = RunReport(status="success", summary_md="сдано")
    holder: dict = {}

    class HangAfterReportSDK:
        ClaudeAgentOptions = FakeOpts

        async def query(self, *, prompt, options):
            yield SimpleNamespace(subtype="init", data={"session_id": "s-r", "model": "m"})
            holder["req"].submitted_report = accepted
            await asyncio.sleep(30)

    async def on_event(kind, text, data):
        pass

    runner = ClaudeCodeRunner(sdk_module=HangAfterReportSDK())
    req = RunRequest(
        task_code="AH-R",
        context_md="ctx",
        persona="Dev",
        cwd_path=str(tmp_path),
        timeouts={"start": 5, "work": 30, "turn_idle": 0.08},
        on_event=on_event,
    )
    holder["req"] = req
    report = await runner.run(req)
    assert report is accepted and report.status == "success"


# --- FR-7: ролевая маршрутизация моделей и сброс устаревшего override -------


async def test_provider_for_uses_role_override_and_fast_model(_test_db, token_key):
    from usecase.settings.agents import create_agent, update_agent
    from usecase.settings.connections import create_connection

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    c1_id = c2_id = agent_id = None
    try:
        async with maker() as s:
            c1 = await create_connection(
                s,
                {
                    "name": "Ant-Wave1",
                    "protocol": "anthropic",
                    "url": "https://api.example.com",
                    "model": "claude-sonnet-4-6",
                    "fast_model": "claude-haiku-4-5",
                    "context_window_tokens": 128000,
                    "token": "sk-ant-test-1234",
                },
            )
            c1_id = c1.id
            c2 = await create_connection(
                s,
                {
                    "name": "OAI-Wave1",
                    "protocol": "openai",
                    "url": "https://oai.example.com/v1",
                    "model": "gpt-5",
                    "fast_model": "gpt-5-mini",
                    "context_window_tokens": 200000,
                    "token": "sk-oai-test-5678",
                },
            )
            c2_id = c2.id
            agent = await create_agent(
                s,
                {
                    "name": "Архитектор-W1",
                    "role": "проектирует",
                    "connection_id": str(c1.id),
                    "model": "claude-opus-4-6",
                },
            )
            agent_id = agent.id
            daemon = Daemon(maker, runner=SimpleNamespace())
            prov = await daemon._provider_for(s, agent.id)
            assert prov is not None
            assert prov["model"] == "claude-opus-4-6"
            assert prov["fast_model"] == "claude-haiku-4-5"
            assert prov["context_window_tokens"] == 128000
            assert prov["connection_name"] == "Ant-Wave1"
            assert prov["proxy_anthropic"] is True

            # Смена подключения без явного `model` сбрасывает устаревший override
            await update_agent(s, agent.id, {"connection_id": str(c2.id)})
            prof = (
                await s.execute(sa.select(AgentProfile).where(AgentProfile.user_id == agent.id))
            ).scalar_one()
            assert prof.model is None

            prov2 = await daemon._provider_for(s, agent.id)
            assert prov2 is not None
            assert prov2["model"] == "gpt-5"
            assert prov2["fast_model"] == "gpt-5-mini"
            assert prov2["bridge_model"].startswith(f"har-{str(c2.id)[:8]}")
            assert prov2["bridge_fast_model"] != prov2["bridge_model"]
    finally:
        async with maker() as s:
            if agent_id is not None:
                await s.execute(
                    sa.text("DELETE FROM agent_profile WHERE user_id = :u"), {"u": str(agent_id)}
                )
                await s.execute(sa.text('DELETE FROM "user" WHERE id = :u'), {"u": str(agent_id)})
            for cid in (c1_id, c2_id):
                if cid is not None:
                    await s.execute(
                        sa.text("DELETE FROM connection WHERE id = :c"), {"c": str(cid)}
                    )
            await s.commit()


# --- FR-4: глобальный API command-policy-mode + per-project override --------


async def test_command_policy_mode_api_and_project_override(client, session):
    r_get = await client.get("/api/v1/command-policy-mode")
    assert r_get.status_code == 200
    assert r_get.json()["mode"] in ("auto", "interactive", "enforce", "off")

    bad = await client.put("/api/v1/command-policy-mode", json={"mode": "yolo"})
    assert bad.status_code == 400

    ok = await client.put("/api/v1/command-policy-mode", json={"mode": "auto"})
    assert ok.status_code == 200
    assert ok.json()["mode"] == "auto"

    r_after = await client.get("/api/v1/command-policy-mode")
    assert r_after.json()["mode"] == "auto"

    # Per-project override через PATCH /api/v1/projects/{id}
    proj = (await session.execute(sa.select(Project).where(Project.mnemonic == "AH"))).scalar_one()
    p_resp = await client.patch(
        f"/api/v1/projects/{proj.id}", json={"commandPolicyMode": "interactive"}
    )
    assert p_resp.status_code == 200
    assert p_resp.json()["ok"] is True
    plist = (await client.get("/api/v1/projects")).json()
    ah_row = next(r for r in plist if r["mnemonic"] == "AH")
    assert ah_row["commandPolicyMode"] == "interactive"

    # Демон уважает per-project override поверх глобального auto
    task_row = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-POL', t.id, 'Т', '', 'todo', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    await session.commit()
    session.expire_all()
    task = await session.get(Task, task_row)
    daemon = Daemon(async_sessionmaker(session.bind, expire_on_commit=False), SimpleNamespace())
    pol = await daemon._command_policy_for(session, task, {"daemon.command_policy": "auto"})
    assert pol["mode"] == "interactive"

    # Сброс на глобальный (None) и восстановление глобального режима
    p_clear = await client.patch(f"/api/v1/projects/{proj.id}", json={"commandPolicyMode": None})
    assert p_clear.status_code == 200
    plist2 = (await client.get("/api/v1/projects")).json()
    ah_row2 = next(r for r in plist2 if r["mnemonic"] == "AH")
    assert ah_row2["commandPolicyMode"] == ""
    await client.put("/api/v1/command-policy-mode", json={"mode": "enforce"})


# --- FR-9.2: реальный LISTEN/NOTIFY harness_wakeup --------------------------


async def test_postgres_listen_and_notify_wakes_daemon(_test_db, monkeypatch):
    import os

    from infrastructure.wakeup import notify_daemon

    from daemon.main import _listen_wakeup

    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    event = asyncio.Event()
    task = asyncio.create_task(_listen_wakeup(event))
    try:
        # Даём подписчику подключиться и выполнить await conn.add_listener(...)
        await asyncio.sleep(0.25)
        assert not event.is_set()
        maker = async_sessionmaker(_test_db, expire_on_commit=False)
        async with maker() as s:
            await notify_daemon(s, "test-wakeup")
            await s.commit()
        await asyncio.wait_for(event.wait(), timeout=2.0)
        assert event.is_set()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# --- FR-6.1 + FR-7: телеметрия run (modelUsed, connectionName, lastContext) -


async def test_usage_last_context_clamped_to_connection_window(
    _test_db, client, token_key, monkeypatch
):
    """Инцидент 21.12.2026: кумулятивные usage-отчёты провайдера раздували
    last_context_tokens до суммарного расхода (4M) — watermark слеп.
    Контекст клампится окном подключения (дефолт 200000)."""
    from usecase.settings.connections import activate_connection, create_connection

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
                "task_relation, checklist, checklist_item, task_assignee RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        conn = await create_connection(
            s,
            {
                "name": "Active-Clamp",
                "protocol": "anthropic",
                "url": "https://api.example.com",
                "model": "claude-sonnet-4-6",
                "token": "sk-ant-clamp-1",
            },
        )
        await activate_connection(s, conn.id)
        type_id = (
            await s.execute(sa.select(TaskType.id).where(TaskType.key == "common_task"))
        ).scalar_one()
        agent = (
            await s.execute(
                pg_insert(User).values(name="Агент-Кламп", user_type="agent").returning(User)
            )
        ).scalar_one()
        task_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                    "status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-CLMP', :tt, 'Т', '', 'review', fv.id, "
                    "'medium', u.id FROM project p, flow_version fv, \"user\" u "
                    "WHERE p.mnemonic='AH' AND fv.task_type_id = :tt "
                    "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
                ),
                {"tt": str(type_id)},
            )
        ).scalar_one()
        assert await reserve_task(s, task_id, agent.id, "review")
        await s.commit()

    class RunawayUsageRunner:
        async def run(self, req: RunRequest):
            await req.emit(
                "usage",
                data={
                    "input": 103000,
                    "output": 38000,
                    "cache": 4070000,
                    "total": 4211000,
                    "last_context": 4176000,  # кумулятивный мусор от провайдера
                },
            )
            return RunReport(status="success", summary_md="готово")

    daemon = Daemon(maker, RunawayUsageRunner())
    cfg = {
        "daemon.timeout_start_seconds": "300",
        "daemon.timeout_work_seconds": "1800",
        "daemon.timeout_turn_idle_seconds": "240",
        "daemon.command_timeout_seconds": "300",
        "daemon.max_attempts": "3",
    }
    await daemon._run_task("AH-CLMP", agent.id, "review", cfg)

    resp = await client.get("/api/v1/tasks/AH-CLMP/runs")
    assert resp.status_code == 200
    runs = resp.json()
    assert len(runs) == 1
    # кламп: не 4.1M, а окно подключения по умолчанию
    assert runs[0]["lastContextTokens"] == 200000


async def test_run_records_model_connection_and_last_context_in_api(_test_db, client, token_key):
    from usecase.settings.connections import activate_connection, create_connection

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
                "task_relation, checklist, checklist_item, task_assignee RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        conn = await create_connection(
            s,
            {
                "name": "Active-Telemetry",
                "protocol": "anthropic",
                "url": "https://api.example.com",
                "model": "claude-sonnet-4-6",
                "token": "sk-ant-tele-9999",
            },
        )
        await activate_connection(s, conn.id)
        type_id = (
            await s.execute(sa.select(TaskType.id).where(TaskType.key == "common_task"))
        ).scalar_one()
        agent = (
            await s.execute(
                pg_insert(User).values(name="Агент-Телеметрия", user_type="agent").returning(User)
            )
        ).scalar_one()
        task_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                    "status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-TEL', :tt, 'Т', '', 'review', fv.id, "
                    "'medium', u.id FROM project p, flow_version fv, \"user\" u "
                    "WHERE p.mnemonic='AH' AND fv.task_type_id = :tt "
                    "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
                ),
                {"tt": str(type_id)},
            )
        ).scalar_one()
        assert await reserve_task(s, task_id, agent.id, "review")
        await s.commit()

    class TelemetryRunner:
        async def run(self, req: RunRequest):
            await req.emit(
                "usage",
                data={
                    "input": 4000,
                    "output": 500,
                    "cache": 16000,
                    "total": 20500,
                    "last_context": 20000,
                },
            )
            return RunReport(status="success", summary_md="готово")

    try:
        daemon = Daemon(maker, TelemetryRunner())
        cfg = {
            "daemon.timeout_start_seconds": "300",
            "daemon.timeout_work_seconds": "1800",
            "daemon.timeout_turn_idle_seconds": "240",
            "daemon.command_timeout_seconds": "300",
            "daemon.max_attempts": "3",
        }
        await daemon._run_task("AH-TEL", agent.id, "review", cfg)

        resp = await client.get("/api/v1/tasks/AH-TEL/runs")
        assert resp.status_code == 200
        runs = resp.json()
        assert len(runs) == 1
        assert runs[0]["modelUsed"] == "claude-sonnet-4-6"
        assert runs[0]["connectionName"] == "Active-Telemetry"
        assert runs[0]["lastContextTokens"] == 20000
        assert runs[0]["tokens"] == 20500
    finally:
        async with maker() as s:
            await s.execute(sa.text("UPDATE connection SET is_active = false"))
            await s.execute(sa.text("DELETE FROM connection WHERE id = :c"), {"c": str(conn.id)})
            await s.commit()
