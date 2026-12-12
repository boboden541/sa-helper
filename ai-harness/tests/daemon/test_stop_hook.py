"""Канал доставки команды остановки агенту (СТ §4.3.2, AH-287).

Пока у прогона есть запрос на остановку (task_run.stop_requested_at), ЛЮБОЙ
вызов инструмента отклоняется с инструкцией: работа остановлена человеком —
описать состояние в handoff_md и завершить отчётом БЕЗ proposed_transition.
Канал крепится ВСЕГДА, когда подключён колбэк, — независимо от режима политики
команд и soft_turns; без запроса и при сбое опроса ничего не блокируется
(fail-open). НФТ: отказ ≤ 1 с, сбор фактов ≤ 2 с (AC-4.3.2.1–5, 7).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import sqlalchemy as sa
from domain.verification.command_policy import policy_from_settings
from repository.models import Checklist, ChecklistItem, Task, TaskRun, TaskRunLog

from daemon.runner.agent_runner import ClaudeCodeRunner, FakeRunner, RunRequest
from daemon.runner.harness_tools import (
    STOP_FACTS_TIMEOUT,
    attach_harness,
    bash_hook,
    stop_hook,
    stop_instruction,
)
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_ask_person import _FakeSDK, _Opts
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

FULL_FACTS = {
    "run_elapsed": "14 мин",
    "open_checklist": [
        "[developer] №3: хук остановки (todo)",
        "[developer] №4: тесты AC (todo)",
    ],
    "worktree": "ветка task/AH-287, есть незакоммиченные изменения",
    "recent_actions": ["- [tool] Read: ai-harness/daemon/runner/harness_tools.py"],
}


def _req(**kw) -> RunRequest:
    return RunRequest(task_code="AH-287", context_md="c", **kw)


def _denied(out) -> str:
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def test_runner_capability_flag():
    """СТ §4.3.2.2 п.2: признак способности читается у обоих раннеров;
    имя закреплено планом AH-286 — их тик читает getattr(..., False)."""
    assert ClaudeCodeRunner.can_deliver_stop is True
    assert FakeRunner.can_deliver_stop is False


def test_stop_instruction_contains_all_facts():
    """AC-4.3.2.2: инструкция несёт все 4 факта и предписание по СТ §4.3.2.2.4."""
    text = stop_instruction(dict(FULL_FACTS))
    assert "остановлена человеком" in text
    assert "НЕ продолжать работу" in text and "НЕ повторять вызовы" in text
    assert "handoff_md" in text and "proposed_transition" in text
    assert "14 мин" in text  # (a) время прогона
    assert "№3: хук остановки" in text and "№4: тесты AC" in text  # (b) с номерами и текстом
    assert "task/AH-287" in text  # (c) ветка копии
    assert "Read: ai-harness/daemon/runner/harness_tools.py" in text  # (d) последние действия


def test_stop_instruction_empty_checklist_and_failed_facts():
    """СТ §4.3.2.2 п.7: пусто — прямо «открытых пунктов нет»;
    AC-4.3.2.3: несобранный факт — пометка «не удалось получить»."""
    assert "открытых пунктов нет" in stop_instruction(dict(FULL_FACTS, open_checklist=[]))
    text = stop_instruction({})  # фактов нет вовсе
    assert text.count("не удалось получить") == 4
    assert "открытых пунктов нет" not in text


async def test_stop_hook_denies_any_tool_and_repeats():
    """AC-4.3.2.1 + СТ §4.3.2.2 п.10: ЛЮБОЙ инструмент отклонён, каждый следующий
    вызов — снова с той же инструкцией; событие отказа в логе с перечнем пунктов."""
    events: list[tuple[str, str]] = []

    async def on_event(kind, text=None, data=None):
        events.append((kind, text or ""))

    async def stop_requested():
        return True

    async def stop_facts():
        return dict(FULL_FACTS)

    req = _req(on_event=on_event, stop_requested=stop_requested, stop_facts=stop_facts)
    hook = stop_hook(req)
    for tool in ("Read", "Bash", "mcp__harness__verify_claims", "Edit"):
        reason = _denied(await hook({"tool_name": tool, "tool_input": {}}))
        assert "остановлена человеком" in reason and "handoff_md" in reason
    stops = [t for k, t in events if k == "stop"]
    assert len(stops) == 4  # событие отказа — на каждый отказ
    assert all("№3: хук остановки" in t for t in stops)  # перечень открытых пунктов в логе
    first = _denied(await hook({"tool_name": "Read", "tool_input": {}}))
    again = _denied(await hook({"tool_name": "Grep", "tool_input": {}}))
    assert first == again


async def test_no_request_or_broken_channel_blocks_nothing():
    """AC-4.3.2.4: без запроса инструменты не блокируются; сбой опроса — fail-open;
    канал не подключён — хук пустой."""
    polls = {"n": 0}

    async def stop_requested():
        polls["n"] += 1
        return False

    async def stop_facts():
        raise AssertionError("факты не должны собираться без запроса")

    hook = stop_hook(_req(stop_requested=stop_requested, stop_facts=stop_facts))
    assert await hook({"tool_name": "Bash", "tool_input": {"command": "npm test"}}) == {}
    assert await hook({"tool_name": "Read", "tool_input": {}}) == {}
    assert polls["n"] == 2

    async def broken():
        raise RuntimeError("db down")

    hook2 = stop_hook(_req(stop_requested=broken))
    assert await hook2({"tool_name": "Bash", "tool_input": {"command": "npm test"}}) == {}
    assert await hook2({"tool_name": "Read", "tool_input": {}}) == {}

    hook3 = stop_hook(_req())  # канал не подключён
    assert await hook3({"tool_name": "Read", "tool_input": {}}) == {}

    # есть только опрос, без источника фактов — отказ всё равно с пометками
    async def yes():
        return True

    only_poll = stop_hook(_req(stop_requested=yes))
    reason = _denied(await only_poll({"tool_name": "Read", "tool_input": {}}))
    assert "не удалось получить" in reason


async def test_stop_hook_attached_always_and_first(monkeypatch):
    """СТ §4.3.2.2 п.1: канал крепится ВСЕГДА, когда подключён колбэк, —
    независимо от режима политики и soft_turns; в списке PreToolUse — первым."""

    async def stop_requested():
        return True

    options = _Opts()
    attach_harness(
        _FakeSDK(),
        _req(stop_requested=stop_requested, command_policy={"mode": "off"}),
        options,
        {"hooks"},
    )
    hooks = options.hooks["PreToolUse"]
    assert len(hooks) == 1 and hooks[0].matcher == ".*"

    options2 = _Opts()

    async def command_ask(cmd):
        return {"allow": True}

    req2 = _req(
        stop_requested=stop_requested,
        command_policy=policy_from_settings({}),
        command_ask=command_ask,
        soft_turns=20,
    )
    attach_harness(_FakeSDK(), req2, options2, {"hooks"})
    hooks2 = options2.hooks["PreToolUse"]
    assert len(hooks2) == 3 and hooks2[0].matcher == ".*" and hooks2[1].matcher == "Bash"

    options3 = _Opts()
    attach_harness(_FakeSDK(), _req(command_policy={"mode": "off"}), options3, {"hooks"})
    assert options3.hooks is None  # без канала, политики и лимита — легаси-вызов
    assert STOP_FACTS_TIMEOUT == 2.0  # НФТ-2: бюджет сбора фактов


async def test_stop_instruction_wins_over_consent_question():
    """AC-4.3.2.5: при включённой политике и запросе — инструкция остановки,
    вопрос согласия человеку не создаётся (порядок хуков SDK не влияет)."""
    asked: list[str] = []
    events: list[str] = []

    async def command_ask(cmd):
        asked.append(cmd)
        return {"allow": True, "always": False}

    async def on_event(kind, text=None, data=None):
        events.append(kind)

    async def stop_requested():
        return True

    async def stop_facts():
        return dict(FULL_FACTS)

    policy = policy_from_settings({})
    req = _req(
        on_event=on_event,
        command_policy=policy,
        command_ask=command_ask,
        stop_requested=stop_requested,
        stop_facts=stop_facts,
    )
    hook = bash_hook(req, policy)
    risky = {"tool_name": "Bash", "tool_input": {"command": "git push origin x"}}
    reason = _denied(await hook(risky))
    assert "остановлена человеком" in reason and "handoff_md" in reason
    assert asked == []  # вопрос согласия не создан
    reason2 = _denied(await hook({"tool_name": "Bash", "tool_input": {"command": "npm test"}}))
    assert "handoff_md" in reason2  # разрешённая политикой команда тоже отклонена
    assert "stop" in events


async def test_nft_denial_latency_and_facts_budget(monkeypatch):
    """НФТ §4.3.2.4: отказ ≤ 1 с; сбор фактов ≤ 2 с — источник с задержкой 10 с
    не срывает доставку, факт заменяется пометкой."""

    async def stop_requested():
        return True

    async def slow_facts():
        await asyncio.sleep(10)
        return dict(FULL_FACTS)

    monkeypatch.setattr("daemon.runner.harness_tools.STOP_FACTS_TIMEOUT", 0.2)
    hook = stop_hook(_req(stop_requested=stop_requested, stop_facts=slow_facts))
    started = time.monotonic()
    reason = _denied(await hook({"tool_name": "Read", "tool_input": {}}))
    assert time.monotonic() - started < 1.0  # команда доставлена, 10 с не ждали
    assert "не удалось получить" in reason

    async def fast_facts():
        await asyncio.sleep(0.05)
        return dict(FULL_FACTS)

    hook2 = stop_hook(_req(stop_requested=stop_requested, stop_facts=fast_facts))
    t0 = time.monotonic()
    reason2 = _denied(await hook2({"tool_name": "Bash", "tool_input": {}}))
    assert time.monotonic() - t0 < 1.0  # НФТ-1: задержка отказ-инструкция
    assert "14 мин" in reason2


async def test_daemon_stop_callbacks_read_marks_and_facts(_test_db):
    """Проводка демона: опрос отметки 0025 и сбор 4 фактов (чеклист, копия, лог)."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        run = TaskRun(task_id=task.id, agent_id=agent_id, status_key="in_progress")
        s.add(run)
        await s.flush()
        cl = Checklist(task_id=task.id, kind="developer")
        s.add(cl)
        await s.flush()
        s.add(ChecklistItem(checklist_id=cl.id, position=1, text="Хук остановки", status="todo"))
        s.add(
            TaskRunLog(
                run_id=run.id,
                seq=1,
                kind="tool",
                text="Read",
                data={"input": {"file_path": "harness_tools.py"}},
            )
        )
        await s.commit()

        poll = daemon._stop_requested_factory(str(run.id))
        assert await poll() is False
        await s.execute(
            sa.text("UPDATE task_run SET stop_requested_at = now() WHERE id = :r"),
            {"r": str(run.id)},
        )
        await s.commit()
        assert await poll() is True  # отметка ставится строке прогона напрямую (до AH-286)

        facts = await daemon._stop_facts_factory(task, str(run.id), None)()
        assert facts["open_checklist"] == ["[developer] №1: Хук остановки (todo)"]
        assert facts["worktree"] == "прогон идёт в корне проекта"
        assert facts["recent_actions"] == ["- [tool] Read: harness_tools.py"]
        assert facts["run_elapsed"]
        assert "Хук остановки" in stop_instruction(facts)

        # с рабочей копией — ветка и состояние грязи
        facts2 = await daemon._stop_facts_factory(task, str(run.id), Path.cwd())()
        assert "ветка" in facts2["worktree"]
