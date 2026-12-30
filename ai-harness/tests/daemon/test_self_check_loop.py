"""Петля harness_check ↔ таймаут тишины модели (AH-495, AH-496, 28–29.12.2026).

harness_check у задачи приёмки исполнял весь каталог истории (17 проверок,
десятки минут) внутри сессии; раннер принимал тишину CLI за молчание модели и
через 600 с обрывал сессию; обрыв не списывал попытку, а агент повторял вызов —
12 + 7 прогонов по кругу. Здесь — три защиты: бюджет harness_check, таймер
тишины стоит, пока работает инструмент демона, предохранитель повторов.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from repository.models import Notification, Task, TaskRun, User

from daemon import checks as checks_mod
from daemon.checks import CheckBudget, CheckDef, run_check, run_checks
from daemon.runner.agent_runner import ClaudeCodeRunner, RunRequest
from daemon.runner.harness_server import _busy_tracking
from daemon.scheduler.idle_limit import IDLE_LIMIT_RULE, idle_streak
from daemon.scheduler.resume import build_resume_delta_prompt, select_resume_candidate
from daemon.scheduler.verification import _checks_payload

# --- раннер: тишина CLI во время инструмента демона — не молчание модели ------


@dataclass
class _Opts:
    cwd: str | None = None
    max_turns: int | None = None
    hooks: dict | None = None
    env: dict | None = None
    mcp_servers: dict | None = None


def _fake_tool(name, desc, schema):
    return lambda handler: handler


def _sdk(script):
    class FakeSDK:
        ClaudeAgentOptions = _Opts

        async def query(self, *, prompt, options):
            yield SimpleNamespace(subtype="init", data={"session_id": "s-busy", "model": "m"})
            async for message in script():
                yield message

    return FakeSDK()


def _request(tmp_path, events, **timeouts) -> RunRequest:
    async def on_event(kind, text, data):
        events.append((kind, text))

    return RunRequest(
        task_code="AH-BUSY",
        context_md="ctx",
        persona="Dev",
        cwd_path=str(tmp_path),
        timeouts={"start": 5, "work": 30, "turn_idle": 0.08, **timeouts},
        on_event=on_event,
    )


async def test_idle_timer_waits_for_daemon_tool(tmp_path):
    """Инструмент демона работает дольше turn_idle — сессия не обрывается."""
    events: list = []
    holder: dict = {}

    async def slow_check(args):
        await asyncio.sleep(0.4)
        return {"content": []}

    async def script():
        tool = _busy_tracking(_fake_tool, holder["req"])("harness_check", "d", {})(slow_check)
        await tool({})
        yield SimpleNamespace(content=None, result="готово")

    req = _request(tmp_path, events)
    holder["req"] = req
    report = await ClaudeCodeRunner(sdk_module=_sdk(script)).run(req)
    assert ("system", "timeout: turn_idle") not in events
    assert report.outcome_code != "timeout_idle"
    assert req.turn_state.get("busy") == {}, "счётчик вызовов очищен"


async def test_idle_timer_fires_after_tool_when_model_silent(tmp_path):
    """Инструмент вернулся, модель молчит — таймер тишины снова работает."""
    events: list = []
    holder: dict = {}

    async def quick_check(args):
        return {"content": []}

    async def script():
        tool = _busy_tracking(_fake_tool, holder["req"])("harness_check", "d", {})(quick_check)
        await tool({})
        await asyncio.sleep(30)
        yield SimpleNamespace(content=None, result="не дойдёт")

    req = _request(tmp_path, events)
    holder["req"] = req
    report = await ClaudeCodeRunner(sdk_module=_sdk(script)).run(req)
    assert report.outcome_code == "timeout_idle"
    assert "ожидание ответа модели" in report.summary_md


async def test_message_arriving_at_idle_timeout_is_not_lost(tmp_path, monkeypatch):
    """Таймер тишины сработал в тот же миг, когда пришло сообщение (инструмент уже
    вернулся): сообщение забирается, сессия не рвётся (флак CI 30.12)."""
    real_wait_for = asyncio.wait_for
    calls = {"n": 0}

    async def racy_wait_for(aw, timeout):
        calls["n"] += 1
        if calls["n"] == 2:  # ожидание после init: ответ готов, но таймер «успел первым»
            await aw
            raise asyncio.TimeoutError
        return await real_wait_for(aw, timeout)

    monkeypatch.setattr(asyncio, "wait_for", racy_wait_for)

    async def script():
        yield SimpleNamespace(content=None, result="готово")

    events: list = []
    report = await ClaudeCodeRunner(sdk_module=_sdk(script)).run(_request(tmp_path, events))
    assert ("system", "timeout: turn_idle") not in events
    assert report.outcome_code != "timeout_idle"
    assert calls["n"] >= 3, "после «таймаута» готовое сообщение забрано следующим ожиданием"


async def test_work_timeout_names_running_tool(tmp_path):
    """Общий лимит работы действует и во время инструмента — и называет его."""
    events: list = []
    holder: dict = {}

    async def endless_check(args):
        await asyncio.sleep(30)
        return {"content": []}

    async def script():
        tool = _busy_tracking(_fake_tool, holder["req"])("harness_check", "d", {})(endless_check)
        await tool({})
        yield SimpleNamespace(content=None, result="не дойдёт")

    req = _request(tmp_path, events, work=0.5)
    holder["req"] = req
    report = await ClaudeCodeRunner(sdk_module=_sdk(script)).run(req)
    assert report.outcome_code == "timeout_work"
    assert "во время инструмента harness_check" in report.summary_md


async def test_busy_tracking_clears_on_error():
    req = SimpleNamespace(turn_state={})

    async def broken(args):
        assert req.turn_state["busy"] == {"x": 1}
        raise RuntimeError("сбой")

    tool = _busy_tracking(_fake_tool, req)("x", "d", {})(broken)
    with pytest.raises(RuntimeError):
        await tool({})
    assert req.turn_state["busy"] == {}


# --- бюджет harness_check ----------------------------------------------------


def _cmd(check_id: str, cmd: str, timeout: int = 600) -> CheckDef:
    return CheckDef(id=check_id, title=f"Проверка {check_id}", cmd=cmd, timeout_sec=timeout)


async def test_budget_defers_cut_and_unstarted_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(checks_mod, "MIN_SLOT_SEC", 1.5)
    budget = CheckBudget(2)
    defs = [_cmd("slow", "sleep 20"), _cmd("quick", "true")]
    started = asyncio.get_running_loop().time()
    out = await run_checks(defs, tmp_path, "in_progress", "work", 600, budget=budget)
    assert asyncio.get_running_loop().time() - started < 5, "вызов не дольше бюджета"
    assert out == []
    assert [d["id"] for d in budget.deferred] == ["slow", "quick"]
    assert "оборвана бюджетом" in budget.deferred[0]["reason"]
    assert "не начата" in budget.deferred[1]["reason"]


async def test_budget_keeps_checks_that_fit(tmp_path):
    budget = CheckBudget(60)
    out = await run_checks(
        [_cmd("quick", "true")], tmp_path, "in_progress", "work", 600, budget=budget
    )
    assert [o.passed for o in out] == [True]
    assert budget.deferred == []


async def test_budget_slot_never_falls_back_to_default(monkeypatch):
    """Остаток меньше секунды не превращается в «лимит не задан» (600 с)."""
    monkeypatch.setattr(checks_mod, "MIN_SLOT_SEC", 0.1)
    budget = CheckBudget(1)
    budget.started -= 0.5
    assert budget.slot(600) == 1


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path(f"/proc/{pid}/status")
    return not (status.exists() and "State:\tZ" in status.read_text())


async def _wait_dead(pid: int) -> bool:
    for _ in range(40):
        if not _alive(pid):
            return True
        await asyncio.sleep(0.1)
    return False


@pytest.mark.skipif(os.name != "posix", reason="группы процессов — POSIX")
async def test_check_timeout_kills_child_processes(tmp_path):
    """Таймаут гасит всю группу: браузер проверки не живёт сиротой."""
    pid_file = tmp_path / "child.pid"
    defn = _cmd("tree", f"sleep 30 & echo $! > {pid_file}; wait", timeout=1)
    out = await run_check(defn, tmp_path, 1)
    assert out.unknowns and not out.passed
    assert await _wait_dead(int(pid_file.read_text()))


@pytest.mark.skipif(os.name != "posix", reason="группы процессов — POSIX")
async def test_cancelled_check_kills_child_processes(tmp_path):
    """Оборванный прогон отменяет проверку — её процессы не доживают до конца."""
    pid_file = tmp_path / "child.pid"
    defn = _cmd("tree", f"sleep 30 & echo $! > {pid_file}; wait")
    job = asyncio.create_task(run_check(defn, tmp_path, 600))
    for _ in range(50):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.05)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert await _wait_dead(int(pid_file.read_text()))


def test_payload_explains_deferred_checks():
    budget = CheckBudget(420)
    budget.defer(_cmd("vis", "x"), "не начата: бюджет сессии исчерпан")
    payload = _checks_payload([], None, budget)
    assert payload["deferred"] == [
        {"id": "vis", "title": "Проверка vis", "reason": "не начата: бюджет сессии исчерпан"}
    ]
    assert "отложено демону: 1" in payload["summary"]
    assert "submit_report" in payload["note"]
    assert "⏭ Проверка vis" in payload["report"]
    assert _checks_payload([], None, CheckBudget(420))["note"] is None


# --- визуальная сверка: лимит на всю проверку, а не на каждый шаг -------------


async def test_visual_limit_covers_retry(tmp_path, monkeypatch):
    import daemon.visual.runner as vr

    calls: list[int] = []

    async def fake_node(job_path, timeout):
        calls.append(timeout)
        await asyncio.sleep(0.7)
        result = {"id": "a", "theme": "light", "width": 1440, "pass": False}
        (job_path.parent / "report.json").write_text(
            json.dumps({"results": [result], "failed": 1}), encoding="utf-8"
        )
        return 1, ""

    monkeypatch.setattr(vr, "_node", fake_node)
    ref = tmp_path / "ref.html"
    ref.write_text("<html></html>", encoding="utf-8")
    defn = CheckDef(
        id="vis",
        title="Сверка",
        cmd="",
        kind="visual",
        spec={"reference": str(ref), "scenarios": [{"id": "a"}], "service_url": "http://svc"},
    )
    ctx = vr.KindContext(task_code="AH-V", project_root=str(tmp_path), passport={"present": True})

    monkeypatch.setattr(vr, "MIN_SLOT_SEC", 1.5)
    out = await vr.run_visual_check(defn, tmp_path, 2, ctx)
    assert len(calls) == 1 and calls[0] <= 2, "на повтор не осталось лимита — повтора нет"
    assert not out.passed and not out.unknowns

    calls.clear()
    monkeypatch.setattr(vr, "MIN_SLOT_SEC", 0.1)
    await vr.run_visual_check(defn, tmp_path, 2, ctx)
    assert len(calls) == 2 and sum(calls) <= 2, "прогон и повтор делят один лимит"


# --- предохранитель: N обрывов тишины подряд — блокировка ----------------------


async def _seed_runs(s, task_id, agent_id, codes: list[str]) -> None:
    """codes — от старого к новому."""
    base = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
    for i, code in enumerate(codes):
        s.add(
            TaskRun(
                task_id=task_id,
                agent_id=agent_id,
                status_key="in_progress",
                started_at=base + dt.timedelta(minutes=i),
                finished_at=base + dt.timedelta(minutes=i, seconds=30),
                outcome="failed",
                reason_code=code,
            )
        )
    await s.commit()


_LAUNCH_CFG = {
    "daemon.max_runs_per_task": "40",
    "daemon.max_attempts": "3",
    "daemon.max_parallel": "4",
    "daemon.timeout_start_seconds": "300",
    "daemon.timeout_work_seconds": "1800",
    "daemon.retry_pauses_minutes": "0",
}


async def test_idle_streak_blocks_task_and_notifies(_test_db):
    from daemon.scheduler.scheduler import Daemon
    from tests.daemon.test_heartbeat_retry import _maker, _ready_task

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await _seed_runs(s, task.id, agent_id, ["timeout_idle"] * 3)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        launched = await daemon._launch_ready(s, {**_LAUNCH_CFG, "daemon.idle_timeout_limit": "3"})
    assert launched == 0
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "blocked" and task.blocked_rule == IDLE_LIMIT_RULE
        assert "Модель замолкала" in (task.blocked_reason or "")
        note = (
            (await s.execute(sa.select(Notification).where(Notification.code == code)))
            .scalars()
            .all()
        )
        assert "idle_timeout_limit" in {n.event_key for n in note}


async def test_idle_streak_counts_only_consecutive_after_reset(_test_db):
    from tests.daemon.test_heartbeat_retry import _maker, _ready_task

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await _seed_runs(s, task.id, agent_id, ["timeout_idle", "denied_gate", "timeout_idle"])
        assert await idle_streak(s, task, 3) == 1, "другой исход прерывает серию"
        await _seed_runs(s, task.id, agent_id, ["timeout_idle", "timeout_idle"])
        task.runs_reset_at = sa.func.now()
        await s.commit()
        await s.refresh(task)
        assert await idle_streak(s, task, 3) == 0, "человек снял блок — счёт с нуля"


async def test_idle_limit_zero_disables_breaker(_test_db):
    from daemon.scheduler.idle_limit import block_idle_loop
    from tests.daemon.test_heartbeat_retry import _maker, _ready_task

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await _seed_runs(s, task.id, agent_id, ["timeout_idle"] * 5)
        assert await block_idle_loop(s, task, {"daemon.idle_timeout_limit": "0"}) is False
        assert task.status_key == "in_progress"


# --- промт возобновления называет причину обрыва ------------------------------


async def test_resume_prompt_explains_interrupted_call(session):
    from tests.daemon.test_wave2_flow_resume_contract import _mk_task

    task = await _mk_task(session, "AH-RES9", status="in_progress")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    now = dt.datetime.now(dt.timezone.utc)
    session.add(
        TaskRun(
            task_id=task.id,
            agent_id=dev.id,
            status_key="in_progress",
            session_id="sess-cut",
            started_at=now - dt.timedelta(minutes=10),
            finished_at=now - dt.timedelta(minutes=1),
            outcome="failed",
            reason_code="timeout_work",
            detail="Таймаут прогона (работа) во время инструмента harness_check — процесс "
            "агента остановлен демоном",
            last_context_tokens=40_000,
        )
    )
    await session.commit()
    cfg = {"daemon.max_resumes_per_session": "3", "daemon.resume_max_context_tokens": "90000"}
    plan = await select_resume_candidate(
        session, task.id, dev.id, "in_progress", cfg, status_kind="work"
    )
    assert plan is not None and plan.mode == "interrupt_resume"
    delta = await build_resume_delta_prompt(session, task, plan)
    assert "Причина обрыва: Таймаут прогона (работа) во время инструмента harness_check" in delta
    assert "Если оборвался harness_check — не повторяй его" in delta
    assert len(delta) <= 3800
