"""Аргументы инструментов для лога прогона (FNR-21 FR-8.2): вынесено из
agent_runner (лимит длины модуля)."""

from __future__ import annotations

from daemon.runner.report_contract import _tail


def _short_input(inp, n: int = 400) -> dict | None:
    """Краткая форма аргументов инструмента для лога (без сырья целиком)."""
    if isinstance(inp, dict):
        return {k: _tail(str(v), 200) for k, v in list(inp.items())[:6]}
    if inp is None:
        return None
    return {"raw": _tail(str(inp), n)}


def _tool_input_for_log(tool_name: str, inp) -> dict | None:
    """Структурированные аргументы инструмента для красивого рендера в RunLogPanel
    (FNR-21 FR-8.2): сохраняет команду Bash и строки diff для Edit/Write с
    безопасным лимитом размера."""
    if not isinstance(inp, dict):
        return _short_input(inp)
    if tool_name == "Bash":
        out = {}
        if "command" in inp:
            out["command"] = _tail(str(inp["command"]), 1500)
        if "description" in inp:
            out["description"] = str(inp["description"])[:300]
        return out or _short_input(inp)
    if tool_name == "Edit":
        out = {}
        for k, lim in (
            ("file_path", 400),
            ("old_string", 3000),
            ("new_string", 3000),
        ):
            if k in inp:
                val = str(inp[k])
                out[k] = val if len(val) <= lim else val[:lim] + "\n…[сокращено]"
        if "replace_all" in inp:
            out["replace_all"] = bool(inp["replace_all"])
        return out or _short_input(inp)
    if tool_name == "Write":
        out = {}
        if "file_path" in inp:
            out["file_path"] = str(inp["file_path"])[:400]
        if "content" in inp:
            val = str(inp["content"])
            out["content"] = val if len(val) <= 3000 else val[:3000] + "\n…[сокращено]"
        return out or _short_input(inp)
    return {k: _tail(str(v), 300) for k, v in list(inp.items())[:6]}
