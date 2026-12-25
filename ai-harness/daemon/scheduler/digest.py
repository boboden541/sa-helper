"""Сводка конвейера за сутки (решение владельца 25.12.2026).

Владелец не дежурит ночью: вместо синхронных вопросов — одна запись утром.
Раз в сутки (после daemon.digest_hour по UTC) демон поднимает уведомление
daily_digest: сколько задач дошло до «Готово», что ждёт решения человека
(блокировки, открытые вопросы), сколько потрачено токенов. Повтор в те же
сутки — no-op по ключу app_setting daemon.digest_last."""

from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession


def digest_text(done: list[str], blocked: list[str], asks: int, raw: int, weighted: int) -> str:
    def _m(n: int) -> str:
        return f"{n / 1e6:.1f} млн"

    lines = [
        f"Готово за сутки: {len(done)}" + (f" ({', '.join(done[:8])})" if done else ""),
        f"Ждут вашего решения: {len(blocked)} в блоке"
        + (f" ({', '.join(blocked[:8])})" if blocked else "")
        + (f", вопросов агентов {asks}" if asks else ""),
        f"Расход за сутки: {_m(raw)} токенов (взвешенно {_m(weighted)})",
    ]
    return "\n".join(lines)


async def tick_daily_digest(session: AsyncSession, cfg: dict[str, str]) -> bool:
    now = dt.datetime.now(dt.timezone.utc)
    try:
        hour = int(cfg.get("daemon.digest_hour") or 6)
    except ValueError:
        hour = 6
    if hour < 0 or now.hour < hour:
        return False
    today = now.date().isoformat()
    last = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'daemon.digest_last'")
        )
    ).scalar_one_or_none()
    if last == today:
        return False
    since = now - dt.timedelta(hours=24)
    done = list(
        (
            await session.execute(
                sa.text(
                    "SELECT DISTINCT t.code FROM chronicle c JOIN task t ON t.id = c.task_id "
                    "WHERE c.event_type = 'transition' AND c.created_at >= :s "
                    "AND t.status_key = 'done' ORDER BY t.code"
                ),
                {"s": since},
            )
        ).scalars()
    )
    blocked = list(
        (
            await session.execute(
                sa.text("SELECT code FROM task WHERE status_key = 'blocked' ORDER BY code")
            )
        ).scalars()
    )
    asks = (
        await session.execute(sa.text("SELECT count(*) FROM task_question WHERE status = 'open'"))
    ).scalar_one()
    weight = float(cfg.get("daemon.budget_cache_weight") or 0.1)
    raw, weighted = (
        await session.execute(
            sa.text(
                "SELECT coalesce(sum(input_tokens + output_tokens + cache_tokens), 0), "
                "coalesce(sum(input_tokens + output_tokens + :w * cache_tokens), 0) "
                "FROM task_run WHERE started_at >= :s"
            ),
            {"s": since, "w": weight},
        )
    ).one()
    from usecase.journal.notifications import raise_event, resolve

    await resolve(session, "DIGEST", ["daily_digest"])
    await raise_event(
        session,
        "DIGEST",
        "daily_digest",
        digest_text(done, blocked, int(asks or 0), int(raw or 0), int(weighted or 0)),
    )
    await session.execute(
        sa.text(
            "INSERT INTO app_setting (key, value) VALUES ('daemon.digest_last', :v) "
            "ON CONFLICT (key) DO UPDATE SET value = :v"
        ),
        {"v": today},
    )
    await session.commit()
    return True
