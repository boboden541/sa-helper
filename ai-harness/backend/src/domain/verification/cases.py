"""Упавшие случаи проверки строками для агента (решение владельца 30.12): название,
ожидали, получили — вместо последней строки сырого вывода («6 passed (1.0m)»)."""

from __future__ import annotations


def _first_line(s: str) -> str:
    for line in (s or "").splitlines():
        if line.strip():
            return " ".join(line.split())
    return ""


def failed_case_lines(artifacts: dict | None, limit: int = 5, cap: int = 240) -> list[str]:
    """Строки упавших случаев из task_check.artifacts вида cases; [] — случаев нет."""
    art = artifacts or {}
    if art.get("kind") != "cases":
        return []
    bad = [c for c in art.get("cases") or [] if isinstance(c, dict) and c.get("passed") is False]
    lines = []
    for c in bad[:limit]:
        line = f"✕ {c.get('title') or 'случай'}"
        exp, act = _first_line(c.get("expected") or ""), _first_line(c.get("actual") or "")
        if exp:
            line += f" — ожидали: {exp}"
            if act:
                line += f"; получили: {act}"
        elif act:
            line += f" — {act}"
        lines.append(line[:cap])
    try:
        total_failed = int(art.get("failed") or len(bad))
    except (TypeError, ValueError):
        total_failed = len(bad)
    if total_failed > len(lines) and lines:
        lines.append(f"… и ещё упавших случаев: {total_failed - len(lines)}")
    return lines
