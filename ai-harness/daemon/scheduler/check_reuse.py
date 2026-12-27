"""Пере-использование зелёной пачки проверок — по каждой проверке (СТ FNR-19
4.2.1, FNR-22 4.1.3).

Условия пере-использования прежние: последняя пачка зелёная, её состав совпадает
с применимыми проверками, продуктовая дельта с зачёта не менялась (коммиты — по
маске печатей, включая принесённые догоном файлы интерфейса; грязная часть —
отпечатком). Новое: решение принимается по каждой проверке. Проверки областей
e2e/visual/story не переносятся никогда — они исполняются заново, а остальные
строки берутся из прежней пачки, чтобы новая пачка была полной для гейта и
следующего пере-использования.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from repository.models import TaskCheck

from daemon.acceptance import ACC_ID_PREFIX
from daemon.checks import (
    DESIGN_REVIEW_PREFIX,
    NO_REUSE_SCOPES,
    CheckConfigError,
    CheckOutcome,
    changed_files,
    load_checks,
    select_checks,
)

CARRIED_PREFIX = "пере-использовано без перегона (FNR-22 4.1.3)"


@dataclass(frozen=True)
class ReusePlan:
    """reuse — переносятся из последней зелёной пачки; rerun — исполняются заново."""

    reuse: frozenset[str]
    rerun: frozenset[str]


async def reuse_plan(
    maker,
    task,
    project_root,
    cwd,
    stamp,
    status_key,
    status_kind,
    has_gate,
    cfg,
    base_branch: str | None = None,
) -> ReusePlan | None:
    """None — пере-использование невозможно, полный перегон."""
    from usecase.task.gates import latest_batch_verdict
    from usecase.task.verify_stamp import (
        _checks_mask,
        checks_stamp_fingerprint,
        product_files_since,
    )

    try:
        defs = load_checks(Path(project_root))
    except CheckConfigError:
        return None
    if not defs:
        return None
    head_part, _, dirty_part = (stamp.head_commit or "").partition(":")
    if not head_part or not dirty_part:
        return None
    timeout = int(cfg.get("daemon.check_timeout_seconds") or 600)
    profile = "fast" if status_kind == "work" else "full"
    changed = await changed_files(Path(cwd), base_branch) if any(d.paths for d in defs) else None
    applicable = {
        d.id: d
        for d, _t in select_checks(
            defs,
            status_key,
            status_kind,
            timeout,
            has_gate,
            profile=profile,
            changed=changed,
        )
        if d.kind != "design_review"
    }
    from usecase.attachment.staleness import stale_check_ids

    async with maker() as s:
        verdict, batch_ids = await latest_batch_verdict(s, task.id)
        committed = await product_files_since(s, task, head_part, mask=_checks_mask)
        # FNR-22 4.3.1 п.8: прошли по прежней версии вложения — исполняются заново
        stale = await stale_check_ids(s, task)
    # проверки приёмки истории (acc-, FNR-22 4.2.4) добавляются к пачке отдельно;
    # строки дизайн-ревью (dr-, 4.3.3) — производные от визуальной сверки, не состав
    ran = {i for i in batch_ids if not i.startswith((ACC_ID_PREFIX, DESIGN_REVIEW_PREFIX))}
    if verdict != "green" or ran != set(applicable):
        return None
    parts = await checks_stamp_fingerprint(Path(cwd))
    if parts is None or parts[1] != dirty_part or committed:
        return None
    rerun = frozenset(
        i
        for i, d in applicable.items()
        if d.scope in NO_REUSE_SCOPES or d.kind != "cmd" or i in stale
    )
    return ReusePlan(reuse=frozenset(applicable) - rerun, rerun=rerun)


async def carried_outcomes(session, task_id, ids) -> list[CheckOutcome]:
    """Строки последней пачки для переносимых проверок — в новую пачку."""
    if not ids:
        return []
    latest = (
        await session.execute(
            sa.select(TaskCheck.batch_id)
            .where(TaskCheck.task_id == task_id)
            .order_by(TaskCheck.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return []
    rows = (
        (
            await session.execute(
                sa.select(TaskCheck)
                .where(
                    TaskCheck.task_id == task_id,
                    TaskCheck.batch_id == latest,
                    TaskCheck.check.in_(list(ids)),
                )
                .order_by(TaskCheck.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [
        CheckOutcome(
            check=r.check,
            title=r.title,
            passed=r.passed,
            detail=f"{CARRIED_PREFIX}: {r.detail or ''}".strip()[:4000],
            unknowns=list(r.unknowns or []),
            claims=list(r.claims or []),
            duration_ms=None,
            artifacts=r.artifacts,
        )
        for r in rows
    ]
