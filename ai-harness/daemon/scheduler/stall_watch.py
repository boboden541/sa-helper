"""Дозор застоя истории (26.12.2026, ночь AH-384: пять детей VERIFIED стояли
12 часов в очереди слияния, прогонов не было, никто не узнал до утра).

Раз в 10 минут: у истории в работе есть открытые дети, но ни прогонов, ни
переходов по ним больше daemon.story_stall_minutes (по умолчанию 60) —
уведомление «история стоит» с перечнем, на чём стоит каждый ребёнок. Снимается
само, как только по истории снова есть движение."""

from __future__ import annotations

import time

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

_EVENT = "story_stalled"


def stall_text(story: str, minutes: int, kids: list[tuple[str, str, bool]]) -> str:
    parts = []
    for code, status, merge_wait in kids:
        parts.append(f"{code} — {status}" + (" (ждёт слияния)" if merge_wait else ""))
    return (
        f"История {story} стоит {minutes} мин: нет ни прогонов, ни переходов по детям. "
        + "; ".join(parts[:10])
    )


class StallWatchMixin:
    async def _tick_story_stall(self, session: AsyncSession, cfg: dict[str, str]) -> int:
        last = getattr(self, "_stall_watch_at", 0.0)
        if time.monotonic() - last < 600:
            return 0
        self._stall_watch_at = time.monotonic()
        try:
            limit = int(cfg.get("daemon.story_stall_minutes") or 60)
        except ValueError:
            limit = 60
        if limit <= 0:
            return 0
        from usecase.journal.notifications import raise_event, resolve

        rows = (
            await session.execute(
                sa.text(
                    "SELECT s.code, "
                    "  EXTRACT(EPOCH FROM (now() - GREATEST("
                    "    (SELECT max(coalesce(r.finished_at, now())) FROM task_run r "
                    "      JOIN task c ON c.id = r.task_id WHERE c.story_id = s.id), "
                    "    (SELECT max(ch.created_at) FROM chronicle ch JOIN task c "
                    "      ON c.id = ch.task_id WHERE c.story_id = s.id "
                    "      AND ch.event_type = 'transition')))) / 60 AS idle "
                    "FROM task s JOIN task_type tt ON tt.id = s.task_type_id "
                    "WHERE tt.key = 'story' AND s.status_key NOT IN "
                    "('done','canceled','completed','zaversheno','pending') "
                    "AND EXISTS (SELECT 1 FROM task c WHERE c.story_id = s.id AND "
                    "c.status_key NOT IN ('done','canceled','zaversheno','completed'))"
                )
            )
        ).all()
        raised = 0
        for code, idle in rows:
            if idle is None:
                continue
            if idle < limit:
                await resolve(session, code, [_EVENT])
                continue
            kids = (
                await session.execute(
                    sa.text(
                        "SELECT c.code, c.status_key, c.merge_pending_since IS NOT NULL "
                        "FROM task c JOIN task s ON s.id = c.story_id WHERE s.code = :s "
                        "AND c.status_key NOT IN ('done','canceled','zaversheno','completed') "
                        "ORDER BY c.code"
                    ),
                    {"s": code},
                )
            ).all()
            await raise_event(
                session, code, _EVENT, stall_text(code, int(idle), [tuple(k) for k in kids])
            )
            raised += 1
        await session.commit()
        return raised
