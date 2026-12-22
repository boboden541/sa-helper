"""AH-379 (инцидент AH-377): гейт blocked берёт причину из поля blocked_reason.

При status=blocked причина вырезалась из хвоста summary (до 500 знаков) —
на карточке она начиналась с оборванного полуслова («…очнице (одна цепочка…»)
и не читалась. Теперь причина берётся из поля отчёта НАПРЯМУЮ (полная связная
фраза «что мешает и что нужно»); выжимка из хвоста summary — fallback
легаси-отчётов без поля (JSON последней строкой мимо инструмента).
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task, User

from daemon.runner import agent_runner as ar
from daemon.scheduler.helpers import blocked_reason_from_summary
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker
from tests.daemon.test_report_tasks_create import _ready_story


def _daemon(maker):
    return Daemon(maker, runner=None)


async def _reload(maker, code: str) -> Task:
    async with maker() as s:
        return (
            await s.execute(sa.select(Task).where(Task.code == code))
        ).scalar_one()


async def test_gate_prefers_blocked_reason_field(_test_db):
    """Причина на карточке — из поля blocked_reason ЦЕЛИКОМ, а не хвост summary."""
    agent_id, code = await _ready_story(_test_db, status="in_progress")
    maker = _maker(_test_db)
    reason = (
        "Нет доступа к БД стенда: нужен пароль от postgres и разблокировка порта 5433."
    )
    summary = (
        "Сделал основную часть работы, но упёрся в доступ к базе данных стенда. "
        + "Детали прогресса и следующий шаг описаны здесь. " * 6
    )
    assert len(summary) > len(reason), "тест осмыслен, когда summary длиннее причины"
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(status="blocked", summary_md=summary, blocked_reason=reason)
        await _daemon(maker)._apply_report(s, task, agent, report, {})

    blocked = await _reload(maker, code)
    assert blocked.status_key == "blocked"
    assert blocked.blocked_rule == "AGENT_REPORT"
    assert blocked.blocked_reason == reason, (
        "причина из поля целиком, а не выжимка из хвоста summary"
    )


async def test_gate_falls_back_to_summary_tail_for_legacy_report(_test_db):
    """Легаси-отчёт без поля (мимо инструмента) — прежнее поведение: хвост
    summary с «…» в начале (обрыв начала причины информативнее её отсутствия)."""
    agent_id, code = await _ready_story(_test_db, status="in_progress")
    maker = _maker(_test_db)
    tail = "Причина: очередь задач не отвечает, нужен рестарт демона и доступ к сети."
    summary = "Работа выполнена частично, прогресс и следующий шаг описаны. " * 12 + tail
    assert len(summary) > 500
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(status="blocked", summary_md=summary)  # поля нет
        await _daemon(maker)._apply_report(s, task, agent, report, {})

    blocked = await _reload(maker, code)
    assert blocked.status_key == "blocked"
    assert blocked.blocked_reason == blocked_reason_from_summary(summary)
    assert blocked.blocked_reason.startswith("…")
    assert tail in blocked.blocked_reason


async def test_gate_short_summary_without_field_is_whole_reason(_test_db):
    """Короткий summary легаси-отчёта без поля целиком становится причиной."""
    agent_id, code = await _ready_story(_test_db, status="in_progress")
    maker = _maker(_test_db)
    summary = "Жду доступ к очереди задач от человека."
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(status="blocked", summary_md=summary)
        await _daemon(maker)._apply_report(s, task, agent, report, {})

    blocked = await _reload(maker, code)
    assert blocked.status_key == "blocked"
    assert blocked.blocked_reason == summary
