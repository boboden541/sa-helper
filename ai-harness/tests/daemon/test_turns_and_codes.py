"""Честный счёт ходов, предупреждение о лимите и точные исходы раннера.

Аудит 09.12: soft_turns считал и tool-результаты (bool(content) — у
UserMessage с ToolResultBlock контент непуст), сессия тратила лимит вдвое
быстрее задуманного; предупреждения не было — исследование умирало без
артефактов; все обрывы писались reason_code=no_transition, и resume молча
не находил сессий для продолжения."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from repository.models import Task

from daemon.runner import agent_runner as ar
from daemon.runner.harness_tools import turn_guard_hook
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


class _Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


import dataclasses


@dataclasses.dataclass
class _Opts:
    cwd: str | None = None
    allowed_tools: list | None = None
    permission_mode: str = "default"
    max_turns: int = 100
    model: str | None = None
    mcp_servers: dict | None = None
    setting_sources: list | None = None


class _MixedSDK:
    """Чередует ходы ассистента и сообщения из одних tool-результатов:
    лимит должен считать только ассистентские."""

    ClaudeAgentOptions = _Opts

    @staticmethod
    async def query(*, prompt, options):
        for _ in range(10):
            yield _Msg(
                subtype=None,
                usage=None,
                message=None,
                result=None,
                content=[_Msg(content="результат инструмента", text=None, name=None)],
            )
        for _ in range(10):
            yield _Msg(subtype=None, usage=None, message=None, result=None, content="шаг")
        yield _Msg(
            subtype=None,
            usage=None,
            message=None,
            result='{"status": "success", "summary_md": "ок"}',
        )


def test_tool_results_not_counted_as_turns():
    assert ar._is_assistant_message(_Msg(content="текст")) is True
    tool_result_only = _Msg(content=[_Msg(content="out", text=None, name=None)])
    assert ar._is_assistant_message(tool_result_only) is False
    assert ar._is_assistant_message(_Msg(type="assistant", content=[])) is True
    assert ar._is_assistant_message(_Msg(type="user", content=[])) is False


async def test_tool_results_do_not_trigger_limit():
    runner = ar.ClaudeCodeRunner(sdk_module=_MixedSDK())
    req = ar.RunRequest(task_code="AH-T", context_md="к", timeouts={"start": 5, "work": 10})
    report = await runner.run(req)
    assert report.status == "success", "10 tool-результатов не должны тратить лимит"


def test_turn_guard_denies_once_at_threshold():
    import asyncio

    async def scenario():
        req = ar.RunRequest(task_code="AH-T", context_md="к", soft_turns=10)
        hook = turn_guard_hook(req, 8, 10)
        # ходы считает раннер: ниже порога вызовы проходят, сколько бы их ни было
        req.turn_state["turns"] = 7
        for _ in range(12):
            assert await hook({"tool_name": "Bash", "tool_input": {"command": "ls"}}) == {}
        req.turn_state["turns"] = 8
        denied = await hook({"tool_name": "Bash", "tool_input": {"command": "ls"}})
        assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "8 из 10" in denied["hookSpecificOutput"]["permissionDecisionReason"]
        # после предупреждения — пропускает, и один раз на всю сессию
        req.turn_state["turns"] = 9
        assert await hook({"tool_name": "Bash", "tool_input": {}}) == {}
        assert await hook({"tool_name": "Read", "tool_input": {}}) == {}
        # инструменты конвейера не блокируются никогда
        assert await hook({"tool_name": "mcp__harness__ask_person", "tool_input": {}}) == {}

    asyncio.run(scenario())


def test_provider_quota_marks():
    assert ar.is_provider_unreachable(
        "API Error: Request rejected (429) · You have reached the 5-hour usage limit"
    )
    assert ar.is_provider_unreachable("The model is overloaded, api_error_status 529")
    assert not ar.is_provider_unreachable("тест не прошёл: import error")


async def test_timeout_start_does_not_burn_attempt(_test_db):
    """Таймаут старта — среда, не агент: попытка целая (по нему решает
    launch-бюджет и человек); остальные обрывы сжигают как раньше."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(__import__("repository.models", fromlist=["User"]).User, agent_id)
        await daemon._apply_report(
            s,
            task,
            agent,
            ar.RunReport(
                status="failed",
                summary_md="Таймаут прогона (старт) — процесс агента остановлен демоном",
                outcome_code="timeout_start",
            ),
            {},
        )
        assert task.retry_count == 0
        await daemon._apply_report(
            s,
            task,
            agent,
            ar.RunReport(
                status="failed",
                summary_md="агент не вернул отчёт по контракту",
                outcome_code="no_report",
            ),
            {},
        )
        assert task.retry_count == 1


class _ThinkingReportSDK:
    """Отчёт приходит thought-блоком (GLM-мост кладёт ответ модели в
    reasoning), затем фоновые уведомления докручивают сессию до мягкого
    лимита. AH-293 14.12: VERIFIED-отчёт тестировщика в 08:42, четыре
    смены сессии отбрасывали его — работа готова, конвейер кружится."""

    ClaudeAgentOptions = _Opts

    @staticmethod
    def _turn(text: str):
        return _Msg(
            subtype=None,
            usage=None,
            message=None,
            result=None,
            content=[_Msg(thinking=text, text=None, name=None)],
        )

    @staticmethod
    async def query(*, prompt, options):
        for i in range(3):
            yield _ThinkingReportSDK._turn(f"шаг работы {i}")
        yield _ThinkingReportSDK._turn(
            '{"status": "success", "summary_md": "VERIFIED: все пункты закрыты",'
            ' "proposed_transition": {"to": "done", "reason": "контрольный раунд чист"}'
            "}"
        )
        for i in range(10):
            yield _ThinkingReportSDK._turn(f"ответ устаревшему уведомлению {i}")


async def test_soft_limit_harvests_report_from_session():
    """Мягкий лимит не выбрасывает уже написанный отчёт: работа завершена,
    лимит догнал сессию на фоновых уведомлениях — отчёт из сессии принимается."""
    runner = ar.ClaudeCodeRunner(sdk_module=_ThinkingReportSDK())
    req = ar.RunRequest(task_code="AH-T", context_md="к", soft_turns=5)
    report = await runner.run(req)
    assert report.status == "success", "отчёт из сессии должен пережить мягкий лимит"
    assert report.proposed_transition == {"to": "done", "reason": "контрольный раунд чист"}


async def test_thinking_block_report_on_normal_end():
    """Отчёт thought-блоком при штатном конце сессии: текст ассистента пуст,
    но отчёт по контракту в сессии есть — не no_report."""
    runner = ar.ClaudeCodeRunner(sdk_module=_ThinkingReportSDK())
    req = ar.RunRequest(task_code="AH-T", context_md="к", soft_turns=None)
    report = await runner.run(req)
    assert report.status == "success"
    assert "VERIFIED" in report.summary_md


class _NoiseSDK:
    """Только размышления без отчёта: мягкий лимит = плановая смена сессии."""

    ClaudeAgentOptions = _Opts

    @staticmethod
    async def query(*, prompt, options):
        for i in range(20):
            yield _Msg(
                subtype=None,
                usage=None,
                message=None,
                result=None,
                content=[_Msg(thinking=f"размышление {i}", text=None, name=None)],
            )


async def test_soft_limit_without_report_stays_soft_turns():
    runner = ar.ClaudeCodeRunner(sdk_module=_NoiseSDK())
    req = ar.RunRequest(task_code="AH-T", context_md="к", soft_turns=5)
    report = await runner.run(req)
    assert report.status == "failed"
    assert report.outcome_code == "soft_turns"


def test_result_message_usage_is_not_turn_context():
    """Итог сессии несёт usage за ВСЮ сессию — окном последнего хода он не
    считается. AH-383 23.12: у штатно завершённых прогонов контекст 200000
    (потолок) при реальных 47K — resume отказывал как «раздутой сессии»."""
    acc = {"input": 0, "output": 0, "cache": 0, "total": 0, "last_context": 0}
    turn = {"input_tokens": 1000, "cache_read_input_tokens": 46000, "output_tokens": 300}
    ar._accumulate_usage(_Msg(usage=turn), acc)
    assert acc["last_context"] == 47000
    session = {"input_tokens": 130000, "cache_read_input_tokens": 520000, "output_tokens": 9000}
    ar._accumulate_usage(_Msg(num_turns=18, usage=session), acc)
    assert acc["last_context"] == 47000


def test_sdk_result_marker_is_num_turns():
    """Признак итога сессии в раннере — поле num_turns: есть у ResultMessage,
    нет у AssistantMessage (в CI SDK не ставится — там тест пропускается)."""
    types = pytest.importorskip("claude_agent_sdk.types")
    assert "num_turns" in {f.name for f in dataclasses.fields(types.ResultMessage)}
    assert "num_turns" not in {f.name for f in dataclasses.fields(types.AssistantMessage)}


class _BlockPerMessageSDK:
    """Как настоящий SDK: каждый блок ответа модели — отдельное сообщение
    с общим message_id ответа; после ответа — tool-результат."""

    ClaudeAgentOptions = _Opts

    @staticmethod
    async def query(*, prompt, options):
        for turn in range(6):
            for block in range(3):
                yield _Msg(
                    subtype=None,
                    usage=None,
                    message=None,
                    result=None,
                    message_id=f"msg_{turn}",
                    content=[_Msg(thinking=f"ответ {turn}, блок {block}", text=None, name=None)],
                )
            yield _Msg(
                subtype=None,
                usage=None,
                message=None,
                result=None,
                content=[_Msg(content="результат инструмента", text=None, name=None)],
            )


async def test_soft_limit_counts_model_responses_not_blocks():
    """AH-383 23.12: 60 «ходов» мягкого лимита оказывались 20 ответами модели —
    счёт шёл по блокам. 6 ответов × 3 блока: лимит 7 не срабатывает, лимит 6 —
    на шестом ответе, а не на шестом блоке."""
    runner = ar.ClaudeCodeRunner(sdk_module=_BlockPerMessageSDK())
    req = ar.RunRequest(task_code="AH-T", context_md="к", soft_turns=7)
    report = await runner.run(req)
    assert report.outcome_code != "soft_turns"
    assert req.turn_state["turns"] == 6

    req = ar.RunRequest(task_code="AH-T", context_md="к", soft_turns=6)
    report = await runner.run(req)
    assert report.outcome_code == "soft_turns"
    assert req.turn_state["turns"] == 6


class _TrickleSDK:
    """Бесконечный поток ПУСТЫХ служебных сообщений: каждый wait_for
    завершается мгновенно по готовому сообщению, и прежний «остаток до
    дедлайна на сообщении» не срабатывал никогда — прогон жил в молчаливом
    потреблении (AH-297 14.12: 17 часов тишины при work-бюджете 60 минут)."""

    ClaudeAgentOptions = _Opts

    @staticmethod
    async def query(*, prompt, options):
        while True:
            yield _Msg(subtype=None, usage=None, message=None, result=None, content=None)


async def test_work_deadline_beats_message_trickle():
    runner = ar.ClaudeCodeRunner(sdk_module=_TrickleSDK())
    req = ar.RunRequest(task_code="AH-T", context_md="к", timeouts={"start": 5, "work": 1})
    report = await runner.run(req)
    assert report.status == "failed"
    assert report.outcome_code == "timeout_work", "wall-clock должен убить прогон по бюджету"
