"""Событийное пробуждение демона через Postgres NOTIFY (FNR-21 FR-9.2).

Best-effort: сбой уведомления никогда не роняет основную транзакцию API.
Демон слушает канал `harness_wakeup` и запускает тик немедленно при паузе,
ответе на вопрос или переходе задачи, не ожидая сна `tick_seconds`.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

WAKEUP_CHANNEL = "harness_wakeup"


async def notify_daemon(session: AsyncSession, reason: str = "event") -> None:
    """Посылает pg_notify в рамках текущей транзакции (доставляется на COMMIT)."""
    try:
        await session.execute(
            sa.text("SELECT pg_notify(:ch, :payload)"),
            {"ch": WAKEUP_CHANNEL, "payload": str(reason)[:120]},
        )
    except Exception:  # noqa: BLE001 — best-effort сигнал
        pass
