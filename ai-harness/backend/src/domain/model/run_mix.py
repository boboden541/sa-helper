"""Состав работы прогона (решение владельца 25.12.2026, B-5.6).

Разбор сессий AH-384 показал: чтение и поиск — 46% токенов, правки — 14%,
стенды — 10%, протокол — 10%; 19 из 69 сессий разработчика не сделали ни
одной правки. Классификатор раскладывает вызовы инструментов прогона по видам
работы — для карточки прогона (GET /runs/{id}/mix) и дозора «сессия без правок»."""

from __future__ import annotations

import re
from collections import Counter

KINDS = ("чтение", "правка", "тесты и сборка", "стенды и e2e", "git", "протокол", "прочее")

_TESTS = re.compile(r"\b(vitest|pytest|tsc|eslint|ruff|vite build|npm run build|npm test)\b")
_STANDS = re.compile(r"\b(playwright|docker|sandbox\.sh|vite preview|curl)\b")
_READS = re.compile(r"^\s*(cd [^;&|]+(&&|;)\s*)?(cat|head|tail|sed -n|grep|rg|ls|find|wc)\b")


def classify_tool(name: str, command: str = "") -> str:
    if name in ("Read", "Grep", "Glob"):
        return "чтение"
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return "правка"
    if name.startswith("mcp__harness__"):
        return "протокол"
    if name == "Bash":
        cmd = command or ""
        if _TESTS.search(cmd):
            return "тесты и сборка"
        if _STANDS.search(cmd):
            return "стенды и e2e"
        if re.match(r"^\s*(cd [^;&|]+(&&|;)\s*)?git\b", cmd):
            return "git"
        if _READS.search(cmd):
            return "чтение"
    return "прочее"


def run_mix(tools: list[tuple[str, str]]) -> dict:
    """[(имя инструмента, команда Bash или "")] → доли по видам работы."""
    counts: Counter[str] = Counter(classify_tool(n, c) for n, c in tools)
    total = sum(counts.values())
    return {
        "total": total,
        "kinds": {k: counts.get(k, 0) for k in KINDS},
        "share": {k: round(counts.get(k, 0) / total, 3) if total else 0.0 for k in KINDS},
        "edits": counts.get("правка", 0),
    }
