"""Умный --resume с дельта-промтом (FNR-21 FR-2).

Вместо холодного старта с нуля при отказах гейта, no_report, раннем обрыве
или свежем возврате на доработку подбирает подходящую SDK-сессию того же
агента и формирует короткий дельта-промт (≤ 3.5 KB), переиспользуя prompt cache.
Раздутые сессии (>= resume_max_context_tokens) и превысившие лимит повторов
(--resume) НЕ возобновляются — для них стартует свежая сессия с handoff.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from daemon.scheduler.helpers import GATE_RETRY_CODES

RESUME_RETRY_REASONS = frozenset(
    set(GATE_RETRY_CODES)
    | {
        "no_report",
        "no_transition",
        "denied_gate",
        "turns_limit",
        "timeout_work",
        "timeout_idle",
        "provider_unreachable",
        "paused",
        "handoff",
    }
)


# CLI на оборванный вызов отвечает «interrupted… retry» — без этой оговорки агент
# повторял тот же долгий вызов в каждой новой сессии
INTERRUPTED_CALL_NOTE = (
    "Обрыв — решение демона, а не сбой инструмента: вызов, на котором оборвалась "
    "сессия, проверь по его следам, прежде чем повторять. Если оборвался harness_check "
    "— не повторяй его: проверки сверх бюджета сессии демон исполнит сам после отчёта."
)


@dataclass(frozen=True)
class ResumePlan:
    session_id: str
    mode: str  # gate_retry | interrupt_resume | rework
    prev_run_id: str
    prev_reason: str | None
    prev_finished_at: dt.datetime | None
    prev_context_tokens: int


async def select_resume_candidate(
    session: AsyncSession,
    task_id,
    agent_id,
    status_key: str,
    cfg: dict[str, str],
    *,
    status_kind: str | None = None,
) -> ResumePlan | None:
    """Подбирает session_id для --resume того же агента или возвращает None."""
    ttl_hours = max(1, int(cfg.get("daemon.resume_ttl_hours") or 24))
    max_resumes = max(0, int(cfg.get("daemon.max_resumes_per_session") or 3))
    max_ctx = max(10_000, int(cfg.get("daemon.resume_max_context_tokens") or 90_000))
    if max_resumes == 0:
        return None

    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=ttl_hours)
    row = (
        (
            await session.execute(
                sa.text(
                    "SELECT id, session_id, status_key, outcome, reason_code, "
                    "started_at, finished_at, coalesce(last_context_tokens, 0) AS ctx "
                    "FROM task_run "
                    "WHERE task_id = :t AND agent_id = :a AND session_id IS NOT NULL "
                    "AND finished_at IS NOT NULL AND finished_at >= :cutoff "
                    "ORDER BY started_at DESC LIMIT 1"
                ),
                {"t": str(task_id), "a": str(agent_id), "cutoff": cutoff},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None

    sid = str(row["session_id"]).strip()
    if not sid:
        return None

    ctx = int(row["ctx"] or 0)
    if ctx >= max_ctx:
        return None

    # Ограничиваем число последовательных --resume одной и той же сессии
    used_count = (
        await session.execute(
            sa.text("SELECT count(*) FROM task_run WHERE task_id = :t AND session_id = :s"),
            {"t": str(task_id), "s": sid},
        )
    ).scalar_one()
    if int(used_count or 0) > max_resumes:
        return None

    outcome = row["outcome"]
    reason = row["reason_code"]
    prev_sk = row["status_key"]
    started_at = row["started_at"]
    finished_at = row["finished_at"]
    duration_sec = (finished_at - started_at).total_seconds() if started_at and finished_at else 0.0

    if prev_sk == status_key and outcome in ("failed", "interrupted"):
        if reason in GATE_RETRY_CODES or reason in ("no_report", "no_transition", "denied_gate"):
            return ResumePlan(
                session_id=sid,
                mode="gate_retry",
                prev_run_id=str(row["id"]),
                prev_reason=reason,
                prev_finished_at=finished_at,
                prev_context_tokens=ctx,
            )
        if reason in (
            "turns_limit",
            "timeout_work",
            "timeout_idle",
            "provider_unreachable",
            "paused",
            "handoff",
        ):
            # Если контекст неизвестен (0), длинные (>15 мин) обрывы не возобновляем
            if ctx == 0 and duration_sec >= 900:
                return None
            return ResumePlan(
                session_id=sid,
                mode="interrupt_resume",
                prev_run_id=str(row["id"]),
                prev_reason=reason,
                prev_finished_at=finished_at,
                prev_context_tokens=ctx,
            )

    # Свежий возврат на доработку (стадия kind='work' после возврата с ревью/QA)
    if prev_sk == status_key and status_kind == "work" and outcome == "success":
        # Требуем известный свежий контекст или короткий прогон (<20 мин)
        if ctx == 0 and duration_sec >= 1200:
            return None
        return ResumePlan(
            session_id=sid,
            mode="rework",
            prev_run_id=str(row["id"]),
            prev_reason=reason,
            prev_finished_at=finished_at,
            prev_context_tokens=ctx,
        )

    return None


async def build_resume_delta_prompt(
    session: AsyncSession,
    task,
    plan: ResumePlan,
    *,
    denied_block: str | None = None,
    sync_conflict: list[str] | None = None,
    base_branch: str = "main",
) -> str:
    """Короткий дельта-промт для --resume (≤ 3.5 KB): только то, что изменилось
    или заблокировало переход — без повторной вставки SKILL и контекста задачи."""
    parts: list[str] = [f"# Продолжение сессии задачи {task.code} (статус: {task.status_key})"]

    if plan.mode == "gate_retry":
        if denied_block:
            parts.append(denied_block)
        elif plan.prev_reason == "no_report":
            parts.append(
                "Прошлый ход завершился без формального отчёта. "
                "Проверь открытые пункты чеклиста через `mcp__harness__checklist_sync` "
                "и сдай итог этапу вызовом `mcp__harness__submit_report`."
            )
        else:
            parts.append(
                f"Прошлый прогон не завершил переход "
                f"(причина: {plan.prev_reason or 'нет перехода'}). "
                "Устрани оставшееся препятствие и вызови `mcp__harness__submit_report`."
            )
    elif plan.mode == "rework":
        parts.append(
            "Задача вернулась на доработку после ревью/тестирования. "
            "Исправь ТОЛЬКО указанные замечания ниже, обнови чеклист и сдай отчёт "
            "через `mcp__harness__submit_report`."
        )
    else:
        parts.append(
            f"Сессия была прервана ({plan.prev_reason or 'обрыв'}). "
            "Продолжай с места остановки без повторения уже сделанного; "
            "закрывай пункты через `mcp__harness__checklist_sync` и заверши "
            "вызовом `mcp__harness__submit_report`."
        )
        if (plan.prev_reason or "").startswith("timeout"):
            detail = (
                await session.execute(
                    sa.text("SELECT detail FROM task_run WHERE id = :r"),
                    {"r": plan.prev_run_id},
                )
            ).scalar_one_or_none()
            if detail:
                parts.append(f"Причина обрыва: {detail.strip()[:300]}")
            parts.append(INTERRUPTED_CALL_NOTE)

    from usecase.task.research_context import research_directive_md

    directive = await research_directive_md(session, task)
    if directive:
        parts.append(directive.strip())

    if sync_conflict:
        from daemon.scheduler.base_sync import sync_conflict_resume

        parts.append(sync_conflict_resume(base_branch, sync_conflict))

    # Новые комментарии (ревью/QA/человек) с момента окончания прошлого прогона
    if plan.prev_finished_at is not None:
        comments = (
            (
                await session.execute(
                    sa.text(
                        "SELECT u.name AS author, c.body FROM task_comment c "
                        'LEFT JOIN "user" u ON u.id = c.author_id '
                        "WHERE c.task_id = :t AND c.created_at > :since "
                        "ORDER BY c.created_at DESC LIMIT 6"
                    ),
                    {"t": str(task.id), "since": plan.prev_finished_at},
                )
            )
            .mappings()
            .all()
        )
        if comments:
            lines = [
                f"- **{c['author'] or 'система'}**: {(c['body'] or '').strip()[:450]}"
                for c in reversed(comments)
            ]
            parts.append("## Новые комментарии\n" + "\n".join(lines))

        if plan.mode == "rework":
            art = (
                (
                    await session.execute(
                        sa.text(
                            "SELECT kind, body_md FROM task_artifact "
                            "WHERE task_id = :t AND kind IN ('review_report', 'qa_report') "
                            "AND created_at > :since "
                            "ORDER BY created_at DESC LIMIT 1"
                        ),
                        {"t": str(task.id), "since": plan.prev_finished_at},
                    )
                )
                .mappings()
                .first()
            )
            if art and art["body_md"]:
                parts.append(
                    f"## Последний отчёт ({art['kind']})\n{str(art['body_md']).strip()[:1200]}"
                )

    # Последняя красная пачка проверок (если есть)
    latest_batch = (
        await session.execute(
            sa.text(
                "SELECT batch_id FROM task_check WHERE task_id = :t "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"t": str(task.id)},
        )
    ).scalar_one_or_none()
    if latest_batch is not None:
        failed = (
            (
                await session.execute(
                    sa.text(
                        "SELECT title, detail FROM task_check "
                        "WHERE task_id = :t AND batch_id = :b AND passed = false LIMIT 5"
                    ),
                    {"t": str(task.id), "b": str(latest_batch)},
                )
            )
            .mappings()
            .all()
        )
        if failed:
            flines = [f"- ❌ {f['title']}: {(f['detail'] or '').strip()[-240:]}" for f in failed]
            parts.append("## Непройденные проверки\n" + "\n".join(flines))

    return "\n\n".join(parts)[:3800]
