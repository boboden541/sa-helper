"""Человекочитаемая причина автоблокировки (решение владельца 25.12.2026).

Прежняя причина склеивала сырые detail прогонов: сортировка по алфавиту
выносила наверх стектрейс SQLAlchemy, обрезка 120 символов рвала слова, вместо
подписи статуса стоял ключ («in_progress»), а «что делать» не было вовсе.
Здесь: сбои группируются по смыслу кода исхода, подпись статуса — из схемы,
последней строкой — действие для человека."""

from __future__ import annotations

from collections import Counter

import sqlalchemy as sa
from domain.model.appeal import plural_ru

# код исхода прогона → понятная формулировка (множественное — через «N раз»)
_CAUSE_TEXT = {
    "timeout_work": "работа агента не уложилась в лимит времени прогона",
    "timeout_idle": "модель долго молчала, прогон остановлен",
    "timeout_start": "агент не стартовал вовремя",
    "runner_error": "сбой запуска агента",
    "prep_race": "сбой подготовки прогона",
    "no_transition": "агент сдал отчёт «не удалось» без предложенного перехода",
    "no_report": "агент не сдал отчёт",
    "turns_limit": "агент исчерпал лимит ходов",
    "stale_status": "задача ушла со статуса во время прогона",
    "evidence_mismatch": "доказательства в отчёте не сошлись с кодом",
}
_GATE_PREFIX = ("checklist", "denied", "unknowns", "artifact", "evidence")


def _cause(code: str | None, detail: str | None) -> str:
    code = (code or "").strip()
    if code in _CAUSE_TEXT:
        return _CAUSE_TEXT[code]
    if code.startswith(_GATE_PREFIX):
        text = (detail or "").strip().split("\n", 1)[0]
        return f"переход отклонён проверкой: {_cut(text, 90)}" if text else "переход отклонён"
    text = (detail or "").strip().split("\n", 1)[0]
    if not text or text.startswith(("(", "Traceback", "sqlalchemy", "asyncpg")):
        return "сбой конвейера"
    return _cut(text, 90)


def _cut(text: str, limit: int) -> str:
    """Обрезка по границе слова — без обрывков посреди слова."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[:limit].rsplit(" ", 1)[0].rstrip(",;:—-")
    return head + "…"


def exhausted_reason(
    fails: list[tuple[str | None, str | None]], status_label: str, used: int, total: int
) -> str:
    """«Агент не довёл этап «В работе»: попытки 3 из 3 — <причины>. Что сделать: …»."""
    counts: Counter[str] = Counter(_cause(code, detail) for code, detail in fails)
    parts = [
        f"{text} ({plural_ru(n, 'раз', 'раза', 'раз')})" if n > 1 else text
        for text, n in counts.most_common(3)
    ]
    what = "; ".join(parts) or "причина не записана"
    action = (
        f"Что сделать: прочитайте последний отчёт или документ передачи на карточке и "
        f"верните задачу в «{status_label}» с комментарием — попытки начнутся заново."
    )
    return _cut(
        f"Агент не довёл этап «{status_label}»: использованы все попытки ({used} из {total}) — "
        f"{what}. {action}",
        500,
    )


async def status_label(session, task, status_key: str) -> str:
    """Подпись статуса из текущей схемы задачи (ключ — только если схемы нет)."""
    from domain.transition.graph import load_graph
    from usecase.task.transition import task_flow_version_id

    try:
        graph = await load_graph(session, await task_flow_version_id(session, task))
        st = graph.status(status_key)
        if st is not None and st.label:
            return st.label
    except (sa.exc.SQLAlchemyError, LookupError, ValueError):
        pass
    return status_key
