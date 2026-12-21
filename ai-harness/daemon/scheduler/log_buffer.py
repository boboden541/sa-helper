"""Пакетный буфер записи строк живого лога прогона (FNR-21 FR-9.1).

Вместо отдельной сессии Postgres + COMMIT на каждое событие SDK (десятки тысяч
транзакций за спринт) события копятся в памяти и сбрасываются одной пакетной
вставкой раз в `flush_interval` секунд или при достижении `batch_size`.
Критичные события (prompt, system, question, answer, policy, stop, report,
check, create_tasks, resource) сбрасываются немедленно — живая лента остаётся
мгновенной для всех важных моментов, а поток thinking/tool/tool_result не
нагружает БД.
"""

from __future__ import annotations

import asyncio
import time

from repository.models import TaskRunLog

_IMMEDIATE_KINDS = frozenset(
    {
        "prompt",
        "system",
        "question",
        "answer",
        "policy",
        "stop",
        "report",
        "check",
        "checklist",
        "create_tasks",
        "resource",
    }
)


class RunLogBuffer:
    def __init__(
        self,
        maker,
        run_id,
        *,
        flush_interval: float = 0.75,
        batch_size: int = 15,
    ) -> None:
        self._maker = maker
        self._run_id = run_id
        self._flush_interval = flush_interval
        self._batch_size = batch_size
        self._seq = 0
        self._pending: list[tuple[int, str, str | None, dict | None]] = []
        self._last_flush = time.monotonic()
        self._lock = asyncio.Lock()

    async def append(
        self, kind: str, text: str | None = None, data: dict | None = None
    ) -> None:
        async with self._lock:
            self._seq += 1
            self._pending.append((self._seq, kind, text, data))
            now = time.monotonic()
            should_flush = (
                kind in _IMMEDIATE_KINDS
                or len(self._pending) >= self._batch_size
                or (now - self._last_flush) >= self._flush_interval
            )
            if should_flush:
                await self._flush_locked()

    async def flush(self) -> None:
        async with self._lock:
            if self._pending:
                await self._flush_locked()

    async def _flush_locked(self) -> None:
        batch = self._pending
        self._pending = []
        self._last_flush = time.monotonic()
        if not batch or not self._run_id:
            return
        async with self._maker() as s:
            s.add_all(
                [
                    TaskRunLog(run_id=self._run_id, seq=seq, kind=kind, text=text, data=data)
                    for seq, kind, text, data in batch
                ]
            )
            await s.commit()
