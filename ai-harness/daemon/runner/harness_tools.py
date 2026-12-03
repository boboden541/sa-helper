"""Инструменты прогона «harness» и политика команд для раннера агента (0021).

In-process MCP-сервер с ask_person (вопрос человеку посреди работы) и
harness_check (программные проверки до отчёта); хук PreToolUse на Bash
оценивает команды программой (разрешить / спросить / отказать). Подключаются
только когда SDK данной версии их поддерживает и запрос раннера их просит.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from domain.verification.command_policy import ALLOW, ASK, MODE_OFF, decide_with_policy

if TYPE_CHECKING:
    from daemon.runner.agent_runner import RunRequest


def harness_tools_note(req: RunRequest) -> str:
    """Подсказка об инструментах прогона — только когда они реально подключены."""
    lines: list[str] = []
    if req.ask_person is not None:
        lines.append(
            "- mcp__harness__ask_person — задать человеку вопрос ПОСРЕДИ работы "
            "(question + choices). Инструмент ждёт ответа. Нет ответа — действуй с "
            "лучшим предположением и укажи его в claims (confidence=inferred). "
            "Не додумывай молча решения, которые принадлежат человеку: порты, удаление "
            "данных, внешние публикации, выбор между вариантами постановки."
        )
    if req.self_check is not None:
        lines.append(
            "- mcp__harness__harness_check — программные проверки проекта (сборка, "
            "тесты, линт) теми же командами, что запустит демон. Вызови ПЕРЕД отчётом; "
            "непройденные проверки блокируют переход — исправь и повтори."
        )
    if not lines:
        return ""
    return "# Инструменты конвейера (вызывай, не полагайся на текст)\n" + "\n".join(lines)


COMMAND_POLICY_NOTE = (
    "# Политика команд\n"
    "Bash-команды проверяет программа: разрушительные (принудительный push, сброс "
    "истории, удаление вне проекта) отклоняются; рискованные (push, публикация, "
    "удаление, привилегии, сеть) требуют согласия человека — спроси через "
    "mcp__harness__ask_person или попроси человека сделать это самому. Коммиты, "
    "тесты, сборка, установка зависимостей — свободно."
)


def ask_person_impl(req: RunRequest):
    """Инструмент ask_person: событие в лог прогона → вопрос в БД → ожидание
    ответа (демон) → ответ агенту текстом."""

    async def ask_person(args, ctx=None):
        question = str((args or {}).get("question") or "").strip()
        choices = (args or {}).get("choices") or []
        if isinstance(choices, str):
            choices = [c.strip() for c in choices.split("\n") if c.strip()]
        if not question:
            return {"content": [{"type": "text", "text": "question обязателен"}]}
        choices = [str(c).strip() for c in choices if str(c).strip()][:8]
        await req.emit("question", text=question[:500], data={"choices": choices})
        result = await req.ask_person(question, choices)
        await req.emit(
            "answer",
            text=str(result.get("answer") or "")[:300] or None,
            data={"answered": bool(result.get("answered"))},
        )
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    return ask_person


def self_check_impl(req: RunRequest):
    """Инструмент harness_check: проверки проекта с записью результата
    (origin=agent) — агент правит до отчёта, раунд не тратит."""

    async def harness_check(args, ctx=None):
        result = await req.self_check()
        await req.emit("check", text=str(result.get("summary") or "")[:500], data=result)
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    return harness_check


def harness_server(sdk, req: RunRequest):
    """In-process MCP-сервер «harness»; None — SDK без поддержки или без инструментов."""
    tool = getattr(sdk, "tool", None)
    create = getattr(sdk, "create_sdk_mcp_server", None)
    if tool is None or create is None or (req.ask_person is None and req.self_check is None):
        return None
    tools: list = []
    names: list[str] = []
    if req.ask_person is not None:
        tools.append(
            tool(
                "ask_person",
                "Задать человеку вопрос посреди работы и дождаться ответа "
                "(choices — варианты ответа)",
                {"question": str, "choices": list},
            )(ask_person_impl(req))
        )
        names.append("ask_person")
    if req.self_check is not None:
        tools.append(
            tool(
                "harness_check",
                "Запустить программные проверки проекта (сборка/тесты/линт) перед отчётом",
                {},
            )(self_check_impl(req))
        )
        names.append("harness_check")
    return create("harness", tools=tools), names


def bash_hook(req: RunRequest, policy: dict):
    """Хук PreToolUse на Bash: allow — пропустить; ask — спросить человека через
    command_ask (вопрос в карточке); refuse/не отвечено — deny с объяснением."""

    async def hook(input_data, tool_use_id=None, context=None):
        data = input_data if isinstance(input_data, dict) else {}
        if data.get("tool_name") not in (None, "Bash"):
            return {}
        cmd = str((data.get("tool_input") or {}).get("command") or "")
        verdict, reason = decide_with_policy(cmd, policy)
        if verdict == ALLOW:
            return {}
        if verdict == ASK and req.command_ask is not None:
            await req.emit("policy", text=f"запрос согласия на команду: {cmd[:200]}")
            res = await req.command_ask(cmd)
            if res.get("allow"):
                await req.emit("policy", text=f"человек разрешил: {cmd[:200]}")
                return {}
            reason = "человек не разрешил команду"
            if res.get("answer"):
                reason += f" ({str(res['answer'])[:200]})"
        await req.emit("policy", text=f"команда отклонена: {cmd[:200]} — {reason}")
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"AI-Harness: {reason}. Разрушительные команды выполняет человек "
                    "сам; для рискованных попросите согласия инструментом ask_person."
                ),
            }
        }

    return hook


def attach_harness(sdk, req: RunRequest, options, fields: set[str]) -> None:
    """Крепит к опциям SDK сервер инструментов и хук политики команд."""
    server = harness_server(sdk, req)
    if server is not None and "mcp_servers" in fields:
        srv, names = server
        servers = dict(getattr(options, "mcp_servers", None) or req.mcp_servers or {})
        servers["harness"] = srv
        options.mcp_servers = servers
        options.allowed_tools = list(options.allowed_tools or []) + [
            f"mcp__harness__{n}" for n in names
        ]
    policy = req.command_policy
    if not policy or policy.get("mode") == MODE_OFF or "hooks" not in fields:
        return  # без политики (легаси-вызов) хук не крепится
    matcher_cls = getattr(sdk, "HookMatcher", None)
    if matcher_cls is None:
        return
    # хук ждёт согласия человека — таймаут хука не должен обрывать ожидание
    timeout = float(policy.get("wait_minutes") or 15) * 60 + 60
    existing = dict(getattr(options, "hooks", None) or {})
    existing["PreToolUse"] = list(existing.get("PreToolUse", [])) + [
        matcher_cls(matcher="Bash", hooks=[bash_hook(req, policy)], timeout=timeout)
    ]
    options.hooks = existing
