"""Здоровье конвейера за окно (аудит 09.12.2026): токены и часы агентов,
доля «повторной работы» (прогоны не-успеха), согласия и их ожидание,
аномалии автопереходов, топ задач по потерянным токенам, тревоги.

Раньше всё это молчало: 171 автоперевод за ночь и 43 % токенов в повторах
обнаружились только ручным разбором БД."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession


async def health(session: AsyncSession, hours: int = 24) -> dict:
    since = sa.text(f"now() - interval '{int(hours)} hours'")
    runs = (
        await session.execute(
            sa.text(
                "SELECT count(*) AS n, "
                "count(*) FILTER (WHERE outcome = 'success') AS ok, "
                "count(*) FILTER (WHERE outcome = 'failed') AS failed, "
                "count(*) FILTER (WHERE outcome = 'interrupted') AS interrupted, "
                "count(*) FILTER (WHERE outcome = 'blocked') AS blocked, "
                "coalesce(sum(input_tokens + output_tokens + cache_tokens), 0) AS tokens, "
                "coalesce(sum(extract(epoch FROM (finished_at - started_at))), 0) AS seconds "
                "FROM task_run WHERE started_at > " + str(since)
            )
        )
    ).first()
    total, ok, failed, interrupted, blocked, tokens, seconds = (
        int(runs[0] or 0),
        int(runs[1] or 0),
        int(runs[2] or 0),
        int(runs[3] or 0),
        int(runs[4] or 0),
        int(runs[5] or 0),
        float(runs[6] or 0),
    )
    waste_runs = failed + interrupted + blocked
    waste = (
        await session.execute(
            sa.text(
                "SELECT coalesce(sum(input_tokens + output_tokens + cache_tokens), 0) "
                "FROM task_run WHERE started_at > "
                + str(since)
                + " AND coalesce(outcome, 'failed') <> 'success'"
            )
        )
    ).scalar()
    waste_tokens = int(waste or 0)

    questions = (
        await session.execute(
            sa.text(
                "SELECT count(*) AS n, "
                "count(*) FILTER (WHERE status = 'expired') AS expired, "
                "coalesce(avg(extract(epoch FROM (answered_at - created_at))), 0) AS wait_s "
                "FROM task_question WHERE kind = 'command' AND created_at > " + str(since)
            )
        )
    ).first()
    consents = int(questions[0] or 0)
    consents_expired = int(questions[1] or 0)
    consents_wait_s = float(questions[2] or 0)

    flaps = (
        await session.execute(
            sa.text(
                "SELECT t.code, count(*) AS n FROM chronicle c "
                "JOIN task t ON t.id = c.task_id "
                "WHERE c.event_type = 'transition' AND c.author_kind = 'auto' "
                "AND c.created_at > " + str(since) + " "
                "GROUP BY t.code ORDER BY n DESC LIMIT 5"
            )
        )
    ).all()

    top_waste = (
        await session.execute(
            sa.text(
                "SELECT t.code, count(*) AS runs, "
                "coalesce(sum(r.input_tokens + r.output_tokens + r.cache_tokens), 0) AS tokens "
                "FROM task_run r JOIN task t ON t.id = r.task_id "
                "WHERE r.started_at > " + str(since) + " "
                "AND coalesce(r.outcome, 'failed') <> 'success' "
                "GROUP BY t.code ORDER BY tokens DESC LIMIT 5"
            )
        )
    ).all()

    alerts: list[dict] = []
    if total >= 5 and waste_runs > total / 2:
        alerts.append(
            {
                "code": "waste_share",
                "message": f"Неуспешных прогонов {waste_runs} из {total} за {hours} ч — "
                "больше половины работы переделывается",
            }
        )
    for code, n in flaps:
        if int(n) >= 40:
            alerts.append(
                {
                    "code": "mirror_flapping",
                    "message": f"История {code}: {n} автопереходов за окно — "
                    "подозрение на цикл автозеркала",
                }
            )
    if consents >= 50:
        alerts.append(
            {
                "code": "consent_storm",
                "message": f"{consents} согласий на команды за {hours} ч — "
                "проверьте политику команд и доверенные хосты",
            }
        )
    if consents_expired:
        alerts.append(
            {
                "code": "consents_expired",
                "message": f"{consents_expired} согласий истекли без ответа — "
                "агенты ждали и ушли ни с чем",
            }
        )

    return {
        "hours": hours,
        "runs": {
            "total": total,
            "success": ok,
            "failed": failed,
            "interrupted": interrupted,
            "blocked": blocked,
            "waste_share": round(waste_runs / total, 2) if total else 0,
        },
        "tokens": {
            "total": tokens,
            "waste": waste_tokens,
            "waste_share": round(waste_tokens / tokens, 2) if tokens else 0,
        },
        "agent_hours": round(seconds / 3600, 1),
        "consents": {
            "total": consents,
            "expired": consents_expired,
            "avg_wait_minutes": round(consents_wait_s / 60, 1),
        },
        "auto_transitions": [{"code": c, "count": int(n)} for c, n in flaps],
        "top_waste_tasks": [
            {"code": c, "runs": int(n), "tokens": int(tk)} for c, n, tk in top_waste
        ],
        "alerts": alerts,
    }
