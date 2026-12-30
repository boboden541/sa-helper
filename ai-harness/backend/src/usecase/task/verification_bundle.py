"""Блок контекста агента о внешних оракулах (0021): результаты программных
проверок, битые ссылки последнего отчёта, открытые неизвестности и ответы
человека на вопросы прошлых прогонов — чтобы следующий агент не повторял
подтверждённое и чинил именно то, что блокирует переход."""

from __future__ import annotations

import sqlalchemy as sa
from domain.verification.cases import failed_case_lines
from repository.models import Task, TaskCheck, TaskClaim, TaskQuestion, Unknown, User
from sqlalchemy.ext.asyncio import AsyncSession

_MAX_ITEMS = 12


async def verification_block(session: AsyncSession, task: Task) -> str | None:
    parts: list[str] = []

    latest_batch = (
        await session.execute(
            sa.select(TaskCheck.batch_id)
            .where(TaskCheck.task_id == task.id)
            .order_by(TaskCheck.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest_batch is not None:
        rows = (
            await session.execute(
                sa.select(
                    TaskCheck.check,
                    TaskCheck.title,
                    TaskCheck.passed,
                    TaskCheck.unknowns,
                    TaskCheck.detail,
                    TaskCheck.origin,
                    TaskCheck.artifacts,
                )
                .where(TaskCheck.task_id == task.id, TaskCheck.batch_id == latest_batch)
                .order_by(TaskCheck.created_at)
            )
        ).all()
        lines = []
        for check, title, passed, unknowns, detail, origin, artifacts in rows:
            ok = passed and not (unknowns or [])
            mark = "✅" if ok else "❌"
            who = "агент (harness_check)" if origin == "agent" else "демон"
            lines.append(f"- {mark} {title} [{who}] (id {check})")
            if unknowns:
                lines.append(f"  - не удалось проверить: {'; '.join(unknowns)[:300]}")
            case_lines = failed_case_lines(artifacts)
            if case_lines:  # упавшие случаи: что ожидали и что получили
                lines += [f"  - {c}" for c in case_lines]
            elif not ok and detail:
                last = detail.strip().splitlines()[-1][:240]
                if last:
                    lines.append(f"  - {last}")
        if lines:
            failed_n = sum(1 for r in rows if not (r[2] and not (r[3] or [])))
            head = "## Программные проверки (.harness/checks.json) — последняя пачка"
            if failed_n:
                head += f": НЕ ПРОЙДЕНО {failed_n} — переход вперёд заблокирован, исправь"
            # FNR-22 4.1.5: ссылка на результат для доказательств «проверено»
            ref = f"Ссылка на эту пачку в доказательствах: check:{str(latest_batch)[:8]}[/<id>]"
            parts.append(head + "\n" + ref + "\n" + "\n".join(lines))

    latest_run = (
        await session.execute(
            sa.select(TaskClaim.run_id)
            .where(TaskClaim.task_id == task.id)
            .order_by(TaskClaim.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    broken = (
        await session.execute(
            sa.select(TaskClaim.text, TaskClaim.verification)
            .where(
                TaskClaim.task_id == task.id,
                TaskClaim.run_id.is_not_distinct_from(latest_run),
                TaskClaim.status == "mismatch",
            )
            .order_by(TaskClaim.created_at)
            .limit(_MAX_ITEMS)
        )
    ).all()
    if broken:
        lines = []
        for text, verification in broken:
            refs = [
                f"{v.get('ref')}: {v.get('detail')}"
                for v in (verification or [])
                if not v.get("ok")
            ]
            lines.append(f"- «{text[:200]}» — битые ссылки: {'; '.join(refs)[:300]}")
        parts.append(
            "## Доказательства не подтвердились (переход заблокирован)\n"
            "Ссылки в claims последнего отчёта вели на несуществующие файлы/строки/цитаты. "
            "Приведи верные ссылки путь:строка (относительно корня репозитория).\n"
            + "\n".join(lines)
        )

    unknowns = (
        await session.execute(
            sa.select(Unknown.question, Unknown.severity, Unknown.question_hash)
            .where(Unknown.task_id == task.id, Unknown.status != "resolved")
            .order_by(Unknown.severity, Unknown.created_at)
            .limit(_MAX_ITEMS)
        )
    ).all()
    if unknowns:
        # id записи в контексте: агент закрывает ПО ID (U-xxxxxxxx), а не
        # дословным воспроизведением полного текста для хэша — раньше агенту
        # показывались 240 знаков из 500+, и high-записи висели вечно
        from domain.verification.citations import unknown_id

        lines = [f"- [{sev}] {unknown_id(h)}: {q[:600]}" for q, sev, h in unknowns]
        high = sum(1 for _q, sev, _h in unknowns if sev in ("high", "critical"))
        head = (
            "## Открытые неизвестности (закрой по id: unknowns отчёта со "
            "status=resolved, resolution — чем закрыто; или снимет человек)"
        )
        if high:
            head += f" — {high} высокой важности блокируют done"
        parts.append(head + "\n" + "\n".join(lines))

    answered = (
        await session.execute(
            sa.select(TaskQuestion.question, TaskQuestion.answer, User.name)
            .outerjoin(User, User.id == TaskQuestion.answered_by)
            .where(TaskQuestion.task_id == task.id, TaskQuestion.status == "answered")
            .order_by(TaskQuestion.created_at.desc())
            .limit(_MAX_ITEMS)
        )
    ).all()
    if answered:
        lines = [
            f"- В: {q[:200]}\n  Ответ ({who or 'человек'}): {str(a)[:300]}"
            for q, a, who in reversed(answered)
        ]
        parts.append(
            "## Ответы человека на вопросы агентов (учитывай как постановку)\n" + "\n".join(lines)
        )

    return "\n\n".join(parts) if parts else None
