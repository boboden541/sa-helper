"""Вопрос агента человеку посреди прогона (0021): вопрос пишется в БД и ждёт
ответа; ответ возвращает инструмент; таймаут — «продолжай с лучшим
предположением»; конец прогона закрывает открытые вопросы. Инструменты
harness (ask_person/harness_check) и хук политики Bash крепятся к опциям SDK."""

from __future__ import annotations

import asyncio
import dataclasses

import sqlalchemy as sa
from repository.models import Notification, Task, TaskQuestion

from daemon.questions import close_open_questions, open_question
from daemon.runner.agent_runner import RunRequest
from daemon.runner.harness_tools import attach_harness, bash_hook
from tests.daemon.appeal_samples import QUESTION
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


async def test_open_question_waits_for_answer(_test_db):
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        task_id = task.id

        # ответ придёт из «карточки» через 0,3 с — пока инструмент ждёт
        async def answer_later():
            await asyncio.sleep(0.3)
            async with maker() as s2:
                q = (await s2.execute(sa.select(TaskQuestion))).scalar_one()
                assert q.status == "open" and q.choices == ["8080", "8088"]
                q.status = "answered"
                q.answer = "8080"
                await s2.commit()

        waiter = asyncio.create_task(
            open_question(
                maker,
                task_id=task_id,
                run_id=None,
                agent_id=agent_id,
                question="Какой порт?",
                choices=["8080", "8088"],
                wait_minutes=0.1,
                task_code=code,
            )
        )
        # уведомление «агент ждёт ответа» поднято, пока вопрос открыт
        await asyncio.sleep(0.05)
        async with maker() as s2:
            notes = (
                (await s2.execute(sa.select(Notification).where(Notification.code == code)))
                .scalars()
                .all()
            )
            assert any(n.event_key == "agent_question" for n in notes)
        await answer_later()
        result = await waiter
        assert result["answered"] is True and result["answer"] == "8080"
        async with maker() as s2:
            open_notes = (
                (
                    await s2.execute(
                        sa.select(Notification).where(
                            Notification.code == code, Notification.resolved_at.is_(None)
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert not open_notes  # ответ снял уведомление


async def test_open_question_times_out_honestly(_test_db):
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        task_id = task.id
    result = await open_question(
        maker,
        task_id=task_id,
        run_id=None,
        agent_id=agent_id,
        question="Удалять ли старую миграцию?",
        choices=None,
        wait_minutes=0.01,  # ~0,6 с — меньше периода опроса
        task_code=code,
    )
    assert result["answered"] is False and result["status"] == "expired"
    assert "лучшим предположением" in result["note"]
    async with maker() as s:
        q = (await s.execute(sa.select(TaskQuestion))).scalar_one()
        assert q.status == "expired" and q.answer is None


async def test_run_end_keeps_questions_open(_test_db):
    """Прогон закончился — открытые вопросы ПЕРЕЖИВАЮТ прогон (решение
    владельца 22.12 «не звать и не ждать»): статус остаётся open, срок
    продлевается до суток от конца прогона, человек отвечает, когда готов."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        s.add(
            TaskQuestion(
                task_id=task.id,
                agent_id=agent_id,
                question="Жду ответа",
                status="open",
            )
        )
        await s.commit()
        from repository.models import TaskRun

        run = TaskRun(task_id=task.id, agent_id=agent_id, status_key="in_progress")
        s.add(run)
        await s.flush()
        touched = await close_open_questions(s, run.id)
        await s.commit()
        assert touched == 0  # вопрос без run_id не трогается — его переживает свой прогон
        s.add(TaskQuestion(task_id=task.id, run_id=run.id, agent_id=agent_id, question="В прогоне"))
        await s.flush()
        touched2 = await close_open_questions(s, run.id)
        await s.commit()
        assert touched2 == 1
        q = (
            await s.execute(sa.select(TaskQuestion).where(TaskQuestion.question == "В прогоне"))
        ).scalar_one()
        assert q.status == "open"  # не cancelled: вопрос пережил прогон
        assert q.expires_at is not None


# ---------- инструменты harness и хук политики ----------


@dataclasses.dataclass
class _Opts:
    cwd: str | None = None
    allowed_tools: list | None = None
    permission_mode: str = "acceptEdits"
    max_turns: int = 10
    mcp_servers: dict | None = None
    hooks: dict | None = None


class _Matcher:
    def __init__(self, matcher=None, hooks=None, timeout=None):
        self.matcher = matcher
        self.hooks = hooks or []
        self.timeout = timeout


class _FakeSDK:
    ClaudeAgentOptions = _Opts
    HookMatcher = _Matcher

    @staticmethod
    def tool(name, description, schema):
        def deco(fn):
            fn.__tool_name__ = name
            return fn

        return deco

    @staticmethod
    def create_sdk_mcp_server(name, tools):
        return {"name": name, "tools": tools}


def _req(**kw) -> RunRequest:
    return RunRequest(task_code="AH-1", context_md="c", **kw)


async def test_harness_tools_attach_to_options():
    seen = {}

    async def ask_person(question, choices=None):
        seen["q"] = (question, choices)
        return {"answered": True, "answer": "да"}

    async def self_check():
        return {"passed": True, "summary": "Проверки: пройдено 1/1", "checks": []}

    async def on_event(kind, text=None, data=None):
        seen.setdefault("events", []).append(kind)

    req = _req(ask_person=ask_person, self_check=self_check, on_event=on_event)
    options = _Opts()
    attach_harness(_FakeSDK(), req, options, {"mcp_servers", "allowed_tools", "hooks"})
    assert "harness" in options.mcp_servers
    assert "mcp__harness__ask_person" in options.allowed_tools
    assert "mcp__harness__harness_check" in options.allowed_tools
    ask = next(
        t for t in options.mcp_servers["harness"]["tools"] if t.__tool_name__ == "ask_person"
    )
    check = next(
        t for t in options.mcp_servers["harness"]["tools"] if t.__tool_name__ == "harness_check"
    )
    question = QUESTION
    out = await ask({"question": question, "choices": "Порт 8080\nПорт 8088"})
    assert '"answer": "да"' in out["content"][0]["text"]
    assert seen["q"] == (question, ["Порт 8080", "Порт 8088"])
    assert seen["events"] == ["question", "answer"]
    out2 = await check({})
    assert "пройдено 1/1" in out2["content"][0]["text"]
    assert "check" in seen["events"]
    # пустой вопрос — не спрашивает человека
    out3 = await ask({"question": "   "})
    assert "обязателен" in out3["content"][0]["text"]


async def test_harness_not_attached_without_callbacks_or_sdk_support():
    options = _Opts()
    attach_harness(_FakeSDK(), _req(), options, {"mcp_servers", "hooks"})
    assert options.mcp_servers is None and options.hooks is None

    class _OldSDK:
        ClaudeAgentOptions = _Opts

    async def ask_person(question, choices=None):
        return {}

    options2 = _Opts()
    attach_harness(_OldSDK(), _req(ask_person=ask_person), options2, {"mcp_servers"})
    assert options2.mcp_servers is None  # старый SDK без tool/create — тихо пропущено


async def test_bash_hook_denies_refused_and_asks_for_risky():
    """Легаси-путь согласия (daemon.command_ask_wait=on); по умолчанию с
    25.12.2026 ASK отказывается без вопроса — test_conveyor_autonomy."""
    from domain.verification.command_policy import policy_from_settings

    policy = policy_from_settings({"daemon.command_ask_wait": "on"})
    events: list[str] = []

    async def on_event(kind, text=None, data=None):
        events.append(text or "")

    allowed: list[str] = []

    async def command_ask(cmd):
        allowed.append(cmd)
        return {"allow": "push" in cmd, "answer": "ок"}

    req = _req(on_event=on_event, command_ask=command_ask)
    hook = bash_hook(req, policy)
    assert await hook({"tool_name": "Bash", "tool_input": {"command": "npm test"}}) == {}
    assert await hook({"tool_name": "Read", "tool_input": {}}) == {}  # не Bash — не наше дело
    denied = await hook({"tool_name": "Bash", "tool_input": {"command": "git reset --hard HEAD~1"}})
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "AI-Harness" in denied["hookSpecificOutput"]["permissionDecisionReason"]
    # пуш агенту не достаётся вовсе (решение владельца 11.12.2026): политика
    # отказывает — хук кладёт deny без согласия и без «всегда»
    push_denied = await hook({"tool_name": "Bash", "tool_input": {"command": "git push origin x"}})
    assert push_denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    refused_by_human = await hook(
        {"tool_name": "Bash", "tool_input": {"command": "rm -rf src/legacy"}}
    )
    assert refused_by_human["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert (
        "человек не разрешил" in refused_by_human["hookSpecificOutput"]["permissionDecisionReason"]
    )
    assert any("отклонена" in e for e in events)
    # режим off — хука нет вообще
    options = _Opts()
    attach_harness(_FakeSDK(), _req(command_policy={"mode": "off"}), options, {"hooks"})
    assert options.hooks is None
    attach_harness(
        _FakeSDK(), _req(command_policy=policy, command_ask=command_ask), options, {"hooks"}
    )
    assert options.hooks["PreToolUse"][0].matcher == "Bash"
    # таймаут хука не меньше ожидания согласия (15 мин + запас)
    assert options.hooks["PreToolUse"][0].timeout >= 15 * 60
